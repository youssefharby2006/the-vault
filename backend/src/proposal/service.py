"""Reading an uploaded brief into the ledger.

The M1 stage, and the only one that talks to a model. It sanitizes each
uploaded document, asks Claude which of the fixed slots the brief already
settles, validates the answer against slots and segments that exist, and
returns facts carrying `from_document` provenance and a real locator.

Concurrency is `asyncio.gather` with the semaphore in `ClaudeProcessManager`
deciding how many Claude processes actually run, matching `AnalyzeDocumentsNode`.
Nothing here second-guesses that limit.

A document whose extraction fails is recorded and dropped, and the rest
continues. The failure costs a question the consultant then gets asked, which
is where the information was coming from anyway. That is why this stage is
allowed to be lossy in a way the reviewer's analysis is not.

Sanitization is not optional and not conditional. The brief is the most
client-specific document this system handles, and every word of it that reaches
Claude goes through the same registry the reviewer uses. Restoration happens at
the API boundary, once, and never here. See ADR-002.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from config import CLAUDE_TIMEOUT_SECONDS
from LLM.interface import ModelServer
from proposal.model import Fact, Slot
from proposal.parser import ProposalParser
from proposal.prompts import build_fact_extraction_prompt
from review.model import DocumentFailure, ReviewDocument
from sanitize.model import SanitizationFailure
from sanitize.detector import SemanticDetector
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)

PARSE_ATTEMPTS = 2


@dataclass
class ExtractionResult:
    """What reading the brief produced, and what it cost.

    The registry comes back with the facts because the values inside them are
    still sanitized. Whoever renders these to a person restores them, and
    nothing else does.
    """

    facts: list[Fact] = field(default_factory=list)
    failures: list[DocumentFailure] = field(default_factory=list)
    registry: EntityRegistry | None = None
    # How many facts each document yielded. Kept because the facts themselves
    # carry a locator but not a document, and "read, found nothing" is a
    # different thing to tell a consultant than "read, found six".
    per_document: dict[str, int] = field(default_factory=dict)


class ProposalService:
    """Model calls for the proposal builder.

    `sanitizer_model_server` MUST be local. This component reads raw client
    material before it has been made safe to send, so handing it a hosted
    backend would defeat the exercise. The API constructs a dedicated Ollama
    server for it rather than reusing the shared generation backend, which is
    configurable to Claude.
    """

    def __init__(
        self,
        client: ClaudeClient,
        sanitizer_model_server: ModelServer,
        parser: ProposalParser | None = None,
        detector: SemanticDetector | None = None,
    ):
        self._client = client
        self._sanitizer_model_server = sanitizer_model_server
        self._parser = parser or ProposalParser()
        # Injectable for the same reason SanitizationService makes it
        # injectable: the local model's judgement is not what most tests are
        # about, and reaching past a constructor to substitute it is how a
        # test starts depending on a private.
        self._detector = detector

    async def extract_facts(
        self,
        documents: list[ReviewDocument],
        slots: list[Slot],
    ) -> ExtractionResult:
        """Read every uploaded document for answers to the given slots."""
        registry = EntityRegistry()

        if not documents:
            return ExtractionResult(registry=registry)

        sanitizer = SanitizationService(
            model_server=self._sanitizer_model_server,
            registry=registry,
            detector=self._detector,
        )

        # The local detector is the slowest thing in this stage and it holds
        # the whole document in one window, so documents are sanitized one at
        # a time. Same reasoning as the reviewer's analysis node.
        sanitization_lock = asyncio.Lock()
        stage_started = time.perf_counter()

        async def read(document: ReviewDocument) -> list[Fact]:
            with timed(
                "extract_facts",
                document_id=document.document_id,
                file_type=document.file_type,
                segments=len(document.parsed.segments),
            ) as line:
                async with sanitization_lock:
                    with timed(
                        "sanitize_document",
                        document_id=document.document_id,
                        chars=len(document.parsed.content),
                    ) as sanitize_line:
                        sanitized = await asyncio.to_thread(
                            sanitizer.sanitize_document, document
                        )
                        sanitize_line["entities"] = len(registry)

                line["sanitize_ms"] = sanitize_line["total_ms"]

                facts = await self._extract_one(sanitized, slots)
                line["facts"] = len(facts)
                return facts

        results = await asyncio.gather(
            *(read(document) for document in documents),
            return_exceptions=True,
        )

        facts: list[Fact] = []
        failures: list[DocumentFailure] = []
        per_document: dict[str, int] = {}

        for document, result in zip(documents, results):
            if isinstance(result, BaseException):
                stage = (
                    "sanitization"
                    if isinstance(result, SanitizationFailure)
                    else "extraction"
                )

                log.error(
                    "brief could not be read at %s (%s)",
                    stage,
                    document.document_id,
                    exc_info=(type(result), result, result.__traceback__),
                )

                failures.append(
                    DocumentFailure(
                        name=document.name,
                        stage=stage,
                        error=str(result) or type(result).__name__,
                        document_id=document.document_id,
                        provenance=document.provenance,
                    )
                )
                continue

            facts.extend(result)
            per_document[document.document_id] = len(result)

        log_timing(
            "stage",
            stage="extract_facts",
            total_ms=elapsed_ms(stage_started),
            documents=len(documents),
            read=len(documents) - len(failures),
            failed=len(failures),
            facts=len(facts),
            entities=len(registry),
            status="ok",
        )

        return ExtractionResult(
            facts=facts,
            failures=failures,
            registry=registry,
            per_document=per_document,
        )

    async def _extract_one(
        self,
        document: ReviewDocument,
        slots: list[Slot],
    ) -> list[Fact]:
        request = ClaudeRequest(
            build_fact_extraction_prompt(document, slots),
            "fact_extraction",
            CLAUDE_TIMEOUT_SECONDS,
        )

        for attempt in range(PARSE_ATTEMPTS):
            response = await self._client.run(request)

            if not response.success:
                raise RuntimeError(
                    response.error or "Claude fact extraction failed."
                )

            try:
                return self._parser.parse_fact_extraction(
                    response.text, document, slots
                )
            except ValueError:
                if attempt == PARSE_ATTEMPTS - 1:
                    raise

        raise RuntimeError(
            "Claude fact extraction retry loop exited unexpectedly."
        )
