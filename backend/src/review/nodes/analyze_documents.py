"""Understand every uploaded document, one Claude call each.

Concurrency is expressed with asyncio.gather, matching EvaluateInternalNode.
How many actually run at once is decided by the semaphore in
ClaudeProcessManager, which is the single place that knows how many Claude
processes this machine will tolerate. Nothing here second-guesses it.

A document whose analysis fails is recorded and dropped, and the rest of the
review continues. The alternative is losing nine good analyses to one bad
response.
"""

from __future__ import annotations

import asyncio
import logging
import time

from langgraph.config import get_stream_writer

from review.model import DocumentAnalysis, DocumentFailure, ReviewDocument
from review.service import ReviewService
from review.state import ReviewState
from LLM.interface import ModelServer
from review.prompts import build_document_analysis_prompt
from sanitize.model import SanitizationFailure
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)


class AnalyzeDocumentsNode:
    def __init__(self, review_service: ReviewService, sanitizer_model_server: ModelServer):
        self._review_service = review_service
        self._sanitizer_model_server = sanitizer_model_server

    async def run(self, state: ReviewState) -> dict:
        documents = state.get("documents", [])
        failures = list(state.get("failures", []))

        registry = EntityRegistry()
        sanitizer = SanitizationService(
            model_server=self._sanitizer_model_server,
            registry=registry
        )

        if not documents:
            return {"analyses": [], "failures": failures, "entity_registry": registry}

        writer = get_stream_writer()
        writer({
            "event": "stage",
            "data": {
                "stage": "analyzing",
                "message": (
                    f"Reading {len(documents)} document"
                    f"{'' if len(documents) == 1 else 's'}"
                ),
            },
        })
        sanitization_lock = asyncio.Lock()

        completed = 0

        async def analyze(document: ReviewDocument):
            nonlocal completed
            try:
                # Two timings, not one. Sanitization is a local-model pass over
                # the whole document and analysis is a queued Claude call, and
                # they fail and slow down for entirely different reasons. A
                # single number over both would hide which one to look at.
                with timed(
                    "document_analysis",
                    document_id=document.document_id,
                    file_type=document.file_type,
                    segments=len(document.parsed.segments),
                ) as line:
                    async with sanitization_lock:
                        with timed(
                            "sanitize_document",
                            document_id=document.document_id,
                            segments=len(document.parsed.segments),
                            # Characters, not content. This is the size of the
                            # text the local detector has to read, which is what
                            # the duration is proportional to.
                            chars=len(document.parsed.content),
                        ) as sanitize_line:
                            sanitized_document = await asyncio.to_thread(
                                sanitizer.sanitize_document,
                                document
                            )
                            sanitize_line["entities"] = len(registry)

                    # The lock serialises sanitization across documents, so
                    # this is the share of the document's total that was spent
                    # waiting for another document's detector pass.
                    line["sanitize_ms"] = sanitize_line["total_ms"]

                    prompt = build_document_analysis_prompt(sanitized_document)
                    line["prompt_chars"] = len(prompt)

                    analysis = await self._review_service.analyze_document(
                        sanitized_document,
                        prompt=prompt,
                    )

                    line["items"] = len(analysis.items)
                    line["information_needs"] = len(analysis.information_needs)

                    return analysis
            finally:
                # Reported as work finishes rather than as it starts, so the
                # count reflects what is done and never runs ahead of it.
                completed += 1
                writer({
                    "event": "stage",
                    "data": {
                        "stage": "analyzing",
                        "message": (
                            f"Read {completed} of {len(documents)}: "
                            f"{document.name}"
                        ),
                    },
                })
                # The same progress in the log, by id rather than by name: a
                # client file name is client data and the log file is not
                # sanitized (FR-30). The message above goes only to the person
                # who uploaded it, over the response stream.
                log.info(
                    "review: read %d of %d (document %s)",
                    completed,
                    len(documents),
                    document.document_id,
                )

        stage_started = time.perf_counter()

        results = await asyncio.gather(
            *(analyze(document) for document in documents),
            return_exceptions=True,
        )

        analyses: list[DocumentAnalysis] = []

        for document, result in zip(documents, results):
            if isinstance(result, BaseException):
                stage = (
                    "sanitization"
                    if isinstance(result, SanitizationFailure)
                    else "analysis"
                )

                log.error(
                    "review document failed at %s (%s)",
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

            analyses.append(result)

        log_timing(
            "stage",
            stage="analyze_documents",
            total_ms=elapsed_ms(stage_started),
            documents=len(documents),
            analysed=len(analyses),
            failed=len(documents) - len(analyses),
            entities=len(registry),
            status="ok",
        )

        return {"analyses": analyses, "failures": failures, "entity_registry": registry}
