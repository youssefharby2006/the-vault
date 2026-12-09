import asyncio
import functools
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from attachments import config as attachments_config
from attachments import store as reference_store
from attachments.fetch import Opener
from attachments.local_reader import LocalReader
from attachments.request import AttachmentRequestError
from attachments.request import resolve as resolve_attachments
from attachments.route import AttachmentRoute
from auth import config as auth_config
from auth import deps as auth_deps
from auth.middleware import SecurityHeadersMiddleware
from auth.model import Authenticated
from auth.router import router as auth_router
from auth.service_token import require_slack_service
from claude.client import ClaudeCLIClient
from claude.fallback import build_backup, with_backup
from claude.interface import ClaudeClient
from claude.model import ClaudeRequest
from conversations import service as conversation_service
from conversations.router import router as conversations_router
from conversations.service import ConversationNotFound
from claude.generation import ClaudeGeneration
from claude.parser import ClaudeParser
from claude.process_manager import ClaudeProcessManager
from claude.service import ClaudeService
from config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GENERATION_BACKEND,
    GENERATION_MODEL,
    PROPOSAL_GENERATION_BACKEND,
    PROPOSAL_GENERATION_MODEL,
    REVIEW_GENERATION_BACKEND,
    REVIEW_GENERATION_MODEL,
    REVIEW_MAX_TOTAL_BYTES,
    SANITIZER_MODEL,
)
from documents.model import ParsedDocument
from documents.parser import DocumentParser
from generation.service import GenerationService
from ingestion_pipeline.service import ingest_external_evidence
from LLM.interface import ModelServer
from LLM.ollama_server import OllamaServer
from LLM.sanitizing_server import CombinedDetector, GuardedDetector, SanitizingServer
from sanitize.client_names import ClientNames
from sanitize.ner_detector import NerDetector, encoder_available
from clickup import config as clickup_config
from clickup import source as clickup_source
from clickup.references import refresh_task as refresh_task_references
from clickup.sync import run_forever as run_clickup_sync
from notion import config as notion_config
from notion.sync import run_forever as run_notion_sync
from refresh import config as refresh_config
from refresh.schedule import run_forever as run_refresh
from logging_config import configure_logging
from observability.instrumentation import (
    AnswerStreamingResponse,
    observe_answers,
    record_answer_path,
)
from observability.runtime import MetricsRuntime
from orchestration.commands import DEFAULT_SOURCE, LOCAL_SOURCES, TABLE_SOURCES, parse_command
from attachments.request import CUSTOM_TASK_ID_RE
from orchestration.local_request import LocalRequestError, parse_local_request
from orchestration.graph import build_graph
from orchestration.state import VaultState
from orchestration.state_logging import (
    log_query_summary,
    log_vault_state,
    merge_state_update,
)
from proposal.checks import (
    ContradictionCheck,
    Risk,
    missing_risks,
    unconfirmed_risk,
)
from proposal.discovery import DiscoveryService, entities_from_registry
from proposal.draft import DraftService, NotDraftable
from proposal.edits import (
    EditInterpreter,
    LedgerEdit,
    ProseEdit,
    UnclearEdit,
    apply_ledger_edit,
)
from proposal.export import DocxExporter, blocked_reason, filename_for
from proposal.generate import SectionGenerator
from proposal.plan import build as build_plan
from proposal.intake import collect_brief
from proposal.ledger import (
    blocking_slots,
    can_export,
    draftable_slots,
    is_plan_ready,
    recommended_gaps,
    slot_status,
)
from proposal.model import BriefRef, Fact, ProposalState
from proposal.sections import BY_ID as SECTION_SPECS
from proposal.service import ProposalService
from proposal.slots import initial_slots
from proposal.wire import sections_from_dict, state_from_dict, state_to_dict
from retrieve.hybrid_retriever import MIN_SEMANTIC_SCORE, HybridRetriever
from review.graph import build_review_graph
from review.intake import IntakeError, collect_documents
from review.model import (
    CrossDocumentReview,
    DocumentAnalysis,
    DocumentFailure,
    DocumentReview,
    ReviewDocument,
    ReviewSynthesis,
)
from review.service import ReviewService
from review.state import ReviewState
from sanitize.model import Entity
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService
from timing import elapsed_ms, log_timing, set_trace, timed
from tools.external_search import ExternalSearch
from tools.vault_search import VaultSearch
from review.research.service import ResearchService
from webui.request_guard import CrossSiteRequestGuard, allowed_origins_from_env
from webui.static_site import mount_frontend

# Taken from the parser rather than restated, so a format added there cannot be
# rejected here by a list nobody remembered to update.
ALLOWED_UPLOAD_EXTENSIONS = DocumentParser.SUPPORTED_EXTENSIONS
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
GRAPH_EVENT_TYPES = {"stage", "sources", "token"}

# Review stages whose message is counts only, so it can go to the log file.
# An allowlist rather than a denylist: a new stage logs its name and nothing
# else until somebody has read its message and added it here. The one that
# made this necessary is "analyzing", which names the uploaded file, and a
# client file name is client data (FR-30).
LOGGABLE_REVIEW_STAGES = frozenset({
    "cross_document_research",
    "cross_document_review",
    "final_review",
    "researching",
    "reviewing_documents",
})
# Uvicorn configures this logger for both host and container startup, so INFO
# state snapshots are visible through the terminal and `docker compose logs`.
logger = logging.getLogger("uvicorn.error")

# Which model writes an answer built from ClickUp material, and which one reads
# an attachment. Claude by the team's 2026-09-11 decision to take Ollama out of
# generation, always behind the sanitization gate: the GLiNER encoder finds the
# names on this machine, they are swapped for placeholders before anything is
# sent, and put back in the answer (LLM/sanitizing_server.py). A prompt the gate
# cannot clean is not sent. "ollama" puts the previous on-machine writer back.
LOCAL_GENERATION_BACKEND = os.environ.get(
    "LOCAL_GENERATION_BACKEND", "claude"
).strip().lower()

# The one detector for that gate. Encoder only, never the generative fallback
# main's `default_detector` would pick: missing weights must stop the send, not
# quietly change which model guards it. Lazy, so building it costs nothing.
# Guarded: loaded once, and run by at most SANITIZER_MAX_CONCURRENT requests
# at a time, because every request shares this one. Beside it, the client-name
# list (sanitize/client_names.py): the one thing that catches a client named
# like a tool or in ordinary words, which no encoder can see.
client_names = ClientNames(os.environ.get("SANITIZER_CLIENT_NAMES_FILE", "").strip() or None)
ner_detector = CombinedDetector(client_names, GuardedDetector(NerDetector()))

app = FastAPI(title="The Vault", version="0.1.0")

# Metrics live on their own loopback socket, not on a route, so they start and
# stop independently of everything load_models() brings up and stay reachable
# while the graph is still warming. Constructing it here reads and validates
# METRICS_* at import: a bad value stops the process instead of quietly
# starting an API nobody can scrape.
metrics_runtime = MetricsRuntime()


@app.on_event("startup")
async def start_metrics() -> None:
    await metrics_runtime.start()


@app.on_event("shutdown")
async def stop_metrics() -> None:
    await metrics_runtime.close()

# Registered innermost first. Starlette inserts each middleware at the front of
# the stack, so the LAST call below is the outermost layer, and reading these
# three in reverse gives the order a request meets them:
#
#   SecurityHeadersMiddleware   outermost: its headers are on every response,
#                               including the ones the two below produce
#   CORSMiddleware              answers preflights and labels the responses
#   CrossSiteRequestGuard       innermost of the three: refuses a cross-site
#                               state change before it reaches a route
#
# The order used to be written the other way round, which put the guard
# outermost and sent its 403s, and CORS's preflight replies, without any
# security header.

# A named list rather than "*", because a browser refuses a wildcard origin on a
# credentialed request and the session cookie makes every request credentialed.
# In the usual deployment the browser and the API share an origin and this list
# is never consulted; it exists for the split dev server.
ALLOWED_ORIGINS = frozenset(auth_config.CORS_ORIGINS) | allowed_origins_from_env()

app.add_middleware(CrossSiteRequestGuard, allowed_origins=ALLOWED_ORIGINS)

app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", auth_config.CSRF_HEADER_NAME],
)

app.add_middleware(SecurityHeadersMiddleware)

app.include_router(auth_router)
app.include_router(conversations_router)

model_server: ModelServer | None = None
retriever: HybridRetriever | None = None
# Its own connection, reading task_comments. Separate from `retriever` because
# they read different tables, and a deployment may have one and not the other.
comment_retriever: HybridRetriever | None = None
# And one reading internal_document_chunks, the task documents, for `/clickup`.
clickup_retriever: HybridRetriever | None = None
# And one reading the Notion pages, in the same table under their own
# collection, for `/notion`.
notion_retriever: HybridRetriever | None = None
docs_retriever: HybridRetriever | None = None
compiled_graph: Any | None = None
review_graph: Any | None = None
# The proposal builder is stateless per turn, so these are services rather than
# a compiled graph. See ADR-002 on why the server holds nothing between turns.
proposal_service: ProposalService | None = None
edit_interpreter: EditInterpreter | None = None
discovery_service: DiscoveryService | None = None
draft_service: DraftService | None = None
contradiction_check: ContradictionCheck | None = None
section_generator: SectionGenerator | None = None
# Held so the plan endpoint can sanitize without rebuilding one. Always local:
# it reads the raw ledger.
sanitizer_server: ModelServer | None = None
startup_error: str | None = None

# The `/attachment` route: opener, local detector, reader, answer writer. None
# when the deployment has switched it off, and the command then says so.
attachment_route: AttachmentRoute | None = None
# The connector's client, used here only to re-read a named task before its
# attachments are opened and to download the files themselves. None without a
# token, in which case the reference table is the whole truth.
attachment_client: clickup_source.TaskSource | None = None

# Stateless and cheap to construct, so it is not part of the startup sequence
# that /health reports on. A parse failure is a per-request problem.
document_parser = DocumentParser()

# The ClickUp poller, when a deployment has switched it on. Held so shutdown can
# ask it to stop, rather than leaving a worker thread mid-embed when the process
# goes away and a document half-written.
clickup_task: "asyncio.Task | None" = None
clickup_stop: "asyncio.Event | None" = None

# The Notion poller, the same lifecycle for the same reasons.
notion_task: "asyncio.Task | None" = None
notion_stop: "asyncio.Event | None" = None

# The weekend freshness sweep. Same lifecycle as the ClickUp poller and for the
# same reason: it re-embeds documents, and a process that goes away mid-embed
# should be asked to stop rather than killed halfway through writing one.
refresh_task: "asyncio.Task | None" = None
refresh_stop: "asyncio.Event | None" = None


@app.on_event("startup")
def load_models() -> None:
    global model_server, retriever, compiled_graph, review_graph, startup_error
    global proposal_service, discovery_service, draft_service, edit_interpreter
    global contradiction_check, sanitizer_server, section_generator
    global comment_retriever, clickup_retriever, notion_retriever, docs_retriever, attachment_route
    log_path = configure_logging()
    logger.info("Logging to console and %s", log_path or "console only")

    # Before anything else. A deployment that is quietly unable to protect a
    # session should not reach the point of serving one, and every failure this
    # raises is a security property somebody thinks they have.
    auth_config.validate()
    if not auth_config.ENFORCE:
        logger.warning(
            "AUTH_ENFORCE is off. /api/ask and /api/upload will answer without "
            "a signed-in user. This is a development setting."
        )
    elif not auth_config.signup_open():
        logger.warning(
            "AUTH_ALLOWED_EMAIL_DOMAINS is empty, so every signup will be "
            "refused. Set it to the company's mail domains."
        )

    # Startup is a real cost: it opens the Postgres connection the retriever
    # holds for the process lifetime, and a container that looks slow to become
    # ready should be able to say so. No trace id, because there is no request.
    set_trace("-", "startup")
    started = time.perf_counter()

    try:
        process_manager = ClaudeProcessManager()
        # Gemini behind Claude when GEMINI_API_KEY is set (claude/fallback.py).
        # One backup for the whole process, so its pacer covers every caller.
        backup = build_backup()
        claude_client = with_backup(
            ClaudeCLIClient(process_manager=process_manager), backup
        )

        def build_model_server(backend: str, model: str, setting: str):
            """Resolve one generation backend by name."""
            if backend == "claude":
                return ClaudeGeneration(client=claude_client)
            if backend == "ollama":
                return OllamaServer(model=model)
            raise ValueError(
                f"{setting} must be either 'ollama' or 'claude', got {backend!r}."
            )

        model_server = build_model_server(
            GENERATION_BACKEND, GENERATION_MODEL, "GENERATION_BACKEND"
        )

        # The sanitizer is never given the shared server. That object is Claude
        # when GENERATION_BACKEND is claude, and this is the one component that
        # reads raw client material before it has been made safe to send.
        sanitizer_model_server = OllamaServer(model=SANITIZER_MODEL)

        generation_service = GenerationService(model_server)

        # The reviewer's final stage can use a different backend from the
        # answer path. Defaults to the same one, so this is a no-op until
        # REVIEW_GENERATION_BACKEND is set.
        review_generation_service = (
            generation_service
            if (
                REVIEW_GENERATION_BACKEND == GENERATION_BACKEND
                and REVIEW_GENERATION_MODEL == GENERATION_MODEL
            )
            else GenerationService(
                build_model_server(
                    REVIEW_GENERATION_BACKEND,
                    REVIEW_GENERATION_MODEL,
                    "REVIEW_GENERATION_BACKEND",
                )
            )
        )
        claude_service = ClaudeService(
            client=claude_client,
            parser=ClaudeParser(),
        )

        # The writer for everything that comes from ClickUp, chosen by
        # LOCAL_GENERATION_BACKEND rather than the shared backend above, and
        # sanitized on the way to Claude.
        local_generation_service = GenerationService(
            _local_model_server(claude_client, GENERATION_MODEL)
        )

        # The confidence floor, for the corpus only. internal_document_chunks and
        # task_comments are different text and have not been calibrated, so
        # the two retrievers below leave it off.
        # Query expansion goes through the same Claude-then-backup client as
        # every other call. On process slots of its own, as when it started
        # the CLI itself: it runs inside retrieval for every plain question,
        # and queueing it behind a review would stall every search.
        expansion_client = with_backup(
            ClaudeCLIClient(
                process_manager=ClaudeProcessManager(
                    max_concurrency=QUERY_EXPANSION_CONCURRENCY
                )
            ),
            backup,
        )
        retriever = HybridRetriever(
            min_semantic_score=MIN_SEMANTIC_SCORE,
            expander=_query_expander(expansion_client),
        )

        # A deployment whose database predates db/comments.sql loses `/comments` and
        # keeps everything else, rather than failing startup over a corpus
        # nobody has asked for yet.
        # The ClickUp and Notion tables' retrievers never expand the question
        # through the Claude CLI: the question is about internal work and
        # stays here. `/comments` reads the whole comments table, both
        # connectors' discussions; `/clickup` and `/notion` share
        # internal_document_chunks and each read their own collection.
        try:
            comment_retriever = HybridRetriever(table="comments", expand_queries=False)
        except Exception as exc:
            comment_retriever = None
            logger.warning(
                "Comment retrieval unavailable, /comments will return nothing: %s", exc
            )
        try:
            clickup_retriever = HybridRetriever(
                table="clickup", expand_queries=False, collection=clickup_config.COLLECTION
            )
        except Exception as exc:
            clickup_retriever = None
            logger.warning(
                "ClickUp retrieval unavailable, /clickup will return nothing: %s", exc
            )
        try:
            notion_retriever = HybridRetriever(
                table="notion", expand_queries=False, collection=notion_config.COLLECTION
            )
        except Exception as exc:
            notion_retriever = None
            logger.warning(
                "Notion retrieval unavailable, /notion will return nothing: %s", exc
            )

        try:
            docs_retriever = HybridRetriever(
                table="docs",
                expand_queries=False,
                source_collections={
                    "clickup": clickup_config.COLLECTION,
                    "notion": notion_config.COLLECTION,
                },
            )
        except Exception as exc:
            docs_retriever = None
            logger.warning("Document retrieval unavailable, /docs will return nothing: %s", exc)

        vault_search = VaultSearch(
            retriever=retriever,
            comment_retriever=comment_retriever,
            clickup_retriever=clickup_retriever,
            notion_retriever=notion_retriever,
            docs_retriever=docs_retriever,
        )
        external_search = ExternalSearch()
        research_service=ResearchService(
            vault_search=vault_search,
            external_search=external_search,
            claude_service=claude_service
        )

        attachment_route = _build_attachment_route(
            generation_service=local_generation_service,
            claude_client=claude_client,
        )

        compiled_graph = build_graph(
            claude_service=claude_service,
            vault_search=vault_search,
            external_search=external_search,
            generation_service=generation_service,
            attachments=attachment_route,
            local_generation_service=local_generation_service,
            # Only when the ClickUp writer is Claude already: the question is
            # about to go there anyway. Back on Ollama, nothing leaves.
            question_split_client=(
                claude_client if LOCAL_GENERATION_BACKEND == "claude" else None
            ),
            question_split_detector=ner_detector,
        )

        review_graph = build_review_graph(
            review_service=ReviewService(client=claude_client),
            generation_service=review_generation_service,
            sanitizer_model_server=sanitizer_model_server,
            research_service=research_service
        )
        proposal_service = ProposalService(
            client=claude_client,
            sanitizer_model_server=sanitizer_model_server,
        )
        discovery_service = DiscoveryService(
            client=claude_client,
            sanitizer_model_server=sanitizer_model_server,
        )
        draft_service = DraftService(
            client=claude_client,
            sanitizer_model_server=sanitizer_model_server,
            research_service=research_service,
        )
        contradiction_check = ContradictionCheck(client=claude_client)
        edit_interpreter = EditInterpreter(client=claude_client)
        sanitizer_server = sanitizer_model_server

        # Independent of the reviewer's backend on purpose: a review arranges
        # findings that already exist, a proposal writes a dozen sections from
        # nothing, and the likely end state is one local and one through
        # Claude. Both default to GENERATION_BACKEND, so nothing moves unless
        # it is asked for.
        section_generator = SectionGenerator(
            generation_service=GenerationService(
                build_model_server(
                    PROPOSAL_GENERATION_BACKEND,
                    PROPOSAL_GENERATION_MODEL,
                    "PROPOSAL_GENERATION_BACKEND",
                )
            )
        )

        startup_error = None
        log_timing(
            "startup",
            generation_backend=GENERATION_BACKEND,
            backup_model=backup.model if backup is not None else "none",
            review_generation_backend=REVIEW_GENERATION_BACKEND,
            proposal_generation_backend=PROPOSAL_GENERATION_BACKEND,
            total_ms=elapsed_ms(started),
            status="ok",
        )
    except Exception as exc:
        startup_error = str(exc)
        log_timing(
            "startup",
            total_ms=elapsed_ms(started),
            status="error",
            error=type(exc).__name__,
        )

    _start_clickup_sync()
    _start_notion_sync()
    _start_refresh()


def _build_attachment_route(
    *, generation_service: GenerationService, claude_client: object
) -> AttachmentRoute | None:
    """Wire the `/attachment` route, if this deployment wants it.

    Reader and writer follow LOCAL_GENERATION_BACKEND, never the shared model
    server. That is Claude by default since 2026-09-11, behind the
    sanitization gate; `ollama` keeps the read on this machine.

    A missing credential is not fatal: a named task then cannot be verified
    live, and the reference table is the whole truth.
    """
    global attachment_client

    if not attachments_config.ENABLED:
        return None

    if clickup_source.credentials_present():
        # Through `clickup.source`, so this follows CLICKUP_SOURCE like the
        # poll and the cleanup do. Built directly it was always ClickUp's own
        # API, which a gateway deployment cannot reach.
        attachment_client = clickup_source.build_client()
    else:
        attachment_client = None
        logger.warning(
            "No ClickUp credential is set for CLICKUP_SOURCE=%s: /attachment can "
            "open Google and web links but not files ClickUp hosts, and cannot "
            "verify a task live.",
            clickup_config.SOURCE,
        )

    return AttachmentRoute(
        opener=Opener(clickup_client=attachment_client, clickup_token=clickup_config.TOKEN),
        # The same ruling as the ClickUp writer: an opened attachment is client
        # material, and whatever reads it sees every window of it.
        reader=LocalReader(
            _local_model_server(claude_client, attachments_config.READER_MODEL)
        ),
        generation_service=generation_service,
        store=reference_store,
    )


def _refresh_task_live(task_id: str):
    """Re-read a named task from ClickUp so its attachment list is current."""
    if attachment_client is None:
        raise RuntimeError("no ClickUp client configured")
    return refresh_task_references(task_id, attachment_client)


def _start_clickup_sync() -> None:
    """Begin polling ClickUp, if this deployment asked for it.

    Opt-in. Nothing about serving answers should start reaching out to a SaaS
    because a module got imported, and a developer running the API locally should
    not quietly begin writing into the shared index.

    A missing token is loud but not fatal: the Vault can still answer questions
    from the corpus it already holds, and refusing to start over a connector
    would trade the whole product for one source.
    """
    global clickup_task, clickup_stop

    if not clickup_config.ENABLED:
        return

    try:
        clickup_config.require_credentials()
    except Exception as exc:
        logger.error("ClickUp sync not started: %s", exc)
        return

    try:
        clickup_stop = asyncio.Event()
        clickup_task = asyncio.get_running_loop().create_task(
            run_clickup_sync(clickup_stop), name="clickup-sync"
        )
        logger.info(
            "ClickUp sync started, polling every %ds into collection %r",
            clickup_config.POLL_INTERVAL_SECONDS,
            clickup_config.COLLECTION,
        )
    except RuntimeError as exc:
        # No running loop: the app was constructed outside one, which happens in
        # tests. Not an error worth failing startup over.
        logger.warning("ClickUp sync not started: %s", exc)


def _start_notion_sync() -> None:
    """Begin polling Notion, if this deployment asked for it.

    Opt-in and non-fatal on a missing token, for the reasons the ClickUp
    poller gives: importing the API must not reach out to a SaaS, and one
    connector that cannot start must not cost the product.
    """
    global notion_task, notion_stop

    if not notion_config.ENABLED:
        return

    try:
        notion_config.require_credentials()
    except Exception as exc:
        logger.error("Notion sync not started: %s", exc)
        return

    try:
        notion_stop = asyncio.Event()
        notion_task = asyncio.get_running_loop().create_task(
            run_notion_sync(notion_stop), name="notion-sync"
        )
        logger.info(
            "Notion sync started, polling every %ds into collection %r",
            notion_config.POLL_INTERVAL_SECONDS,
            notion_config.COLLECTION,
        )
    except RuntimeError as exc:
        # No running loop: the app was constructed outside one, as in tests.
        logger.warning("Notion sync not started: %s", exc)


def _start_refresh() -> None:
    """Begin the weekend freshness sweep, if this deployment asked for it.

    Opt-in, like the ClickUp poller. The sweep fetches the public web and
    rewrites the index, and neither should begin because a module got imported.

    The loop itself decides whether the window is open, so starting it on a
    Tuesday is correct and does nothing until Saturday.
    """
    global refresh_task, refresh_stop

    if not refresh_config.ENABLED:
        return

    try:
        refresh_stop = asyncio.Event()
        refresh_task = asyncio.get_running_loop().create_task(
            run_refresh(refresh_stop), name="refresh-sweep"
        )
        logger.info(
            "Refresh sweep scheduled for %s over %s",
            refresh_config.describe_window(),
            ", ".join(refresh_config.COLLECTIONS),
        )
    except RuntimeError as exc:
        # No running loop, which happens in tests. Not worth failing startup.
        logger.warning("Refresh sweep not started: %s", exc)


@app.on_event("shutdown")
async def close_models() -> None:
    """Let indexing finish, then close the retriever.

    Indexing runs outside any request now, so uvicorn's own wait for in-flight
    requests does not cover it. A bounded wait here is the replacement: a
    document caught mid-run is recoverable, because the pipeline locks per
    document and writes its ledger entry last, but finishing is cheaper than
    recovering.

    Bounded, because a shutdown that hangs is worse than one index write lost.
    """
    if _background:
        done, pending = await asyncio.wait(
            list(_background), timeout=SHUTDOWN_DRAIN_SECONDS
        )
        if pending:
            logger.warning(
                "shutting down with %d background task(s) unfinished",
                len(pending),
            )

    if clickup_task is not None and clickup_stop is not None:
        clickup_stop.set()
        try:
            # Long enough for a pass that is mid-document to finish it, short
            # enough that a restart is not held hostage by one embed.
            await asyncio.wait_for(clickup_task, timeout=30)
        except asyncio.TimeoutError:
            logger.warning("ClickUp sync did not stop in time, cancelling")
            clickup_task.cancel()
        except Exception:
            logger.exception("ClickUp sync raised on shutdown")

    if notion_task is not None and notion_stop is not None:
        notion_stop.set()
        try:
            await asyncio.wait_for(notion_task, timeout=30)
        except asyncio.TimeoutError:
            logger.warning("Notion sync did not stop in time, cancelling")
            notion_task.cancel()
        except Exception:
            logger.exception("Notion sync raised on shutdown")

    if refresh_task is not None and refresh_stop is not None:
        refresh_stop.set()
        try:
            # Longer than the ClickUp poller's grace period: a sweep can be
            # mid-embed, and that stage is measured in tens of seconds.
            await asyncio.wait_for(refresh_task, timeout=120)
        except asyncio.TimeoutError:
            logger.warning("Refresh sweep did not stop in time, cancelling")
            refresh_task.cancel()
        except Exception:
            logger.exception("Refresh sweep raised on shutdown")

    if retriever is not None:
        retriever.close()
    if comment_retriever is not None:
        comment_retriever.close()
    if clickup_retriever is not None:
        clickup_retriever.close()
    if notion_retriever is not None:
        notion_retriever.close()
    if docs_retriever is not None:
        docs_retriever.close()
    if attachment_route is not None:
        attachment_route.opener.close()
    if attachment_client is not None:
        attachment_client.close()


# ------------------------------------------------------------------ /health


@app.get("/api/health")
def health() -> dict:
    generation_ok = model_server.health() if model_server else False
    return {
        "status": "ok" if generation_ok and compiled_graph else "degraded",
        "generation_backend": GENERATION_BACKEND,
        "generation": generation_ok,
        # What answers when Claude cannot. None means no backup is configured.
        "backup_model": GEMINI_MODEL if GEMINI_API_KEY else None,
        "ollama": generation_ok if GENERATION_BACKEND == "ollama" else None,
        "retriever_loaded": retriever is not None,
        "graph_ready": compiled_graph is not None,
        "review_graph_ready": review_graph is not None,
        # Surfaced because a review leaving the machine for its final
        # write-up is a policy choice, and a policy choice should be
        # visible rather than buried in an environment variable.
        "review_generation_backend": REVIEW_GENERATION_BACKEND,
        # A sync that is enabled but not running is the failure worth seeing:
        # it looks identical to "off" from the outside, and means documents are
        # quietly not arriving.
        "clickup_sync": (
            "running"
            if clickup_task is not None and not clickup_task.done()
            else "enabled-but-stopped"
            if clickup_config.ENABLED
            else "disabled"
        ),
        "notion_sync": (
            "running"
            if notion_task is not None and not notion_task.done()
            else "enabled-but-stopped"
            if notion_config.ENABLED
            else "disabled"
        ),
        # Whether the answering endpoints are gated, and whether anyone can
        # still be given an account. A deployment that is open and does not know
        # it is the failure worth seeing from outside.
        # A sweep that is enabled but not running looks identical to one that
        # is off, and means the corpus is quietly going stale.
        "refresh_sweep": (
            "scheduled"
            if refresh_task is not None and not refresh_task.done()
            else "enabled-but-stopped"
            if refresh_config.ENABLED
            else "disabled"
        ),
        "auth_enforced": auth_config.ENFORCE,
        "frontend": frontend_mounted,
        "signup_open": auth_config.signup_open(),
        # Whether `/attachment` can answer, and whether it can reach the files
        # ClickUp hosts. Enabled-but-unavailable means startup failed before
        # the route was built and the command will say it is switched off.
        "attachment_reader": (
            "ready"
            if attachment_route is not None
            else "enabled-but-unavailable"
            if attachments_config.ENABLED
            else "disabled"
        ),
        "attachment_clickup_client": attachment_client is not None,
        "clickup_retriever_loaded": clickup_retriever is not None,
        "notion_retriever_loaded": notion_retriever is not None,
        "docs_retriever_loaded": docs_retriever is not None,
        "comment_retriever_loaded": comment_retriever is not None,
        "startup_error": startup_error,
    }


# -------------------------------------------------------------------- /ask


# What the Slack route says to a command. The three commands read client work,
# and ADR-004 rules that nothing from ClickUp leaves the machine; a Slack
# channel is not on it. The browser is the only place they run.
SERVICE_COMMANDS_REFUSED = (
    "In Slack, The Vault answers from the documentation only. /clickup, "
    "/notion, /docs, /comments and /attachment read internal work, which stays on "
    "the machine: ask those in the browser."
)


@app.post("/api/ask", response_model=None)
async def ask(
    request: Request,
    # The gate. Returns 401 before a single retrieval runs, so an unauthenticated
    # caller costs nothing and learns nothing about the corpus.
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> StreamingResponse | JSONResponse:
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = {}
    return await _answer(request, body, caller=caller)


async def _answer(
    request: Request,
    body: object,
    *,
    caller: Authenticated | None,
    service: str | None = None,
) -> StreamingResponse | JSONResponse:
    """Answer one question, for the browser or for a service such as Slack.

    `body` is the parsed request, already validated by the route that owns
    it. `service` names a non-browser caller: it has no account, so nothing is
    persisted for it, and it is refused the commands that read client work.
    """
    stream = body.get("stream", True) if isinstance(body, dict) else True
    if not isinstance(stream, bool):
        return JSONResponse({"error": {"message": "stream must be a boolean.",
                                      "code": "invalid_request"}}, status_code=400)

    def error(message: str, code: str, status: int = 400):
        if stream:
            return _error_stream(message, code)
        return JSONResponse({"error": {"message": message, "code": code}}, status_code=status)

    # A question that is not text (null, a list, a number) is refused the same
    # way as a missing one, rather than as a bare 500.
    raw = body.get("question") if isinstance(body, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return error("A question is required.", "invalid_request")
    if compiled_graph is None:
        return error("Service is not ready.", "service_unavailable", 503)
    typed = raw.strip()

    # Resolved once, here. `/comments` reads the task discussions instead of the
    # documentation, and the choice travels through the graph as plain state so
    # that nothing downstream reinterprets it and no model decides it (FR-16).
    question, source = parse_command(typed)
    if service is not None and source != DEFAULT_SOURCE:
        return error(SERVICE_COMMANDS_REFUSED, "invalid_request")

    # `/attachment` is resolved here, before the graph, because it needs the
    # reference table and possibly a live ClickUp read, and because a request
    # it has to refuse should be refused with a reason rather than answered.
    attachments_state: list[dict] | None = None
    # One list of questions and an optional task, whichever command set them.
    task_id: str | None = None
    queries: list[str] | None = None
    if source == "attachments":
        if attachment_route is None:
            return error(
                "Attachment reading is switched off on this deployment.", "attachments_disabled"
            )
        try:
            resolved = await asyncio.to_thread(
                resolve_attachments,
                question,
                store=reference_store,
                refresh=_refresh_task_live if attachment_client is not None else None,
            )
        except AttachmentRequestError as exc:
            return error(str(exc), "invalid_request")
        except Exception:
            logger.exception("Could not resolve an attachment request")
            return error(
                "Could not look up attachments right now.", "attachments_unavailable"
            )
        question = resolved.query
        attachments_state = [item.as_state() for item in resolved.references]
        queries = list(resolved.queries)

    # `/comments` and `/clickup`: the same shape as `/attachment` without the
    # attachment link. An optional task narrows retrieval to that task, and
    # one question or a bracketed list of them gets one answer each.
    if source in TABLE_SOURCES:
        try:
            local = parse_local_request(question, source=source)
        except LocalRequestError as exc:
            return error(str(exc), "invalid_request")
        task_id, queries, question = local.task_id, local.queries, local.query
        if task_id and source != "notion" and CUSTOM_TASK_ID_RE.match(task_id):
            # Everything is stored and filtered under ClickUp's own id, so a
            # custom id narrowed retrieval to nothing and every question came
            # back "not in this task". Refused the way /attachment refuses it.
            return error(
                f"{task_id} is a custom task id, and The Vault can only narrow to a "
                "task by ClickUp's own id. Name the task by that id, such as 868j1zcc7.",
                "invalid_request",
            )

    if not question:
        return error("A question is required.", "invalid_request")

    initial_state: VaultState = {
        "question": question,
        "source": source,
        "evidence": [],
    }
    if isinstance(body, dict) and body.get("response_profile") == "slack":
        # A delivery profile changes only the final presentation prompt. The
        # original question continues through planning and retrieval unchanged.
        initial_state["response_profile"] = "slack"
    if attachments_state is not None:
        initial_state["attachments"] = attachments_state
    if queries is not None:
        initial_state["queries"] = queries
    if task_id:
        initial_state["task_id"] = task_id

    # The client holds the parsed document and returns it with each question,
    # so an attachment survives a backend reload and never becomes server state
    # that has to be expired. It is read for this answer only: nothing here
    # writes it to the index (FR-19).
    document = _document_from_payload(body.get("document") if isinstance(body, dict) else None)
    if document is not None:
        initial_state["document"] = document

    # Where this turn gets written, and what was said before it.
    #
    # Only for a signed-in caller. With AUTH_ENFORCE off there is nobody to own
    # a conversation, so the answer streams and nothing is persisted, which is
    # the same behaviour this endpoint had before conversations existed.
    conversation_id: str | None = None
    created = False
    if caller is not None:
        try:
            conversation_id, created = await asyncio.to_thread(
                conversation_service.resolve_target,
                conversation_id=body.get("conversation_id") if isinstance(body, dict) else None,
                user_id=caller.user.id,
                question=question,
                title=body.get("title") if isinstance(body, dict) else None,
            )
        except ConversationNotFound:
            return error("That conversation does not exist.", "not_found")
        except Exception:
            # A transcript nobody can write is not a reason to refuse an
            # answer. The question is served and the log carries the failure.
            logger.exception("Could not resolve a conversation for this question")

    if conversation_id is not None:
        # Before the graph runs, so a question survives a crash, a disconnect,
        # or a model that never answers.
        try:
            await asyncio.to_thread(
                conversation_service.record_question,
                conversation_id,
                question=typed,
                attachment=(
                    {"name": document.name, "size": len(document.content)}
                    if document is not None
                    else None
                ),
                source=source,
            )
            # The planner already contextualizes against prior turns; until now
            # nothing gave it any, so a follow-up such as "what about the second
            # one" could not be resolved.
            #
            # Only the corpus path has a planner. A local question gets no
            # history: nothing on its path reads one, and its own turns never
            # enter the planner's history either (history_for_prompt).
            if source not in LOCAL_SOURCES:
                # `caller` is not None here: `conversation_id` is only ever set
                # from resolve_target, which needs one.
                assert caller is not None
                history = await asyncio.to_thread(
                    functools.partial(
                        conversation_service.history_for_prompt,
                        conversation_id,
                        user_id=caller.user.id,
                    )
                )
                # The turn just recorded is the question itself, which is
                # passed separately. Including it would make the planner treat
                # the thing being asked as context for itself.
                if len(history) > 1:
                    initial_state["history"] = history[:-1]
        except Exception:
            logger.exception("Could not record the question for %s", conversation_id)

    if not stream:
        sources: list[dict[str, Any]] = []
        conversation: dict[str, Any] = {}
        async with aclosing(_ask_events(
            initial_state, request, conversation_id=conversation_id,
            conversation_created=created,
            user_id=caller.user.id if caller is not None else None,
        )) as events:
            async for event, payload in events:
                if event == "sources":
                    sources = payload.get("sources", [])
                elif event == "conversation":
                    conversation = payload
                elif event == "done":
                    return JSONResponse({**payload, "sources": sources, **conversation})
                elif event == "error":
                    return JSONResponse({"error": payload}, status_code=500)
        return error("Unable to answer right now.", "graph_failed", 500)

    return AnswerStreamingResponse(
        _stream_graph(
            initial_state,
            request,
            conversation_id=conversation_id,
            conversation_created=created,
            user_id=caller.user.id if caller is not None else None,
        ),
        media_type="text/event-stream",
        headers=_stream_headers(),
    )


async def _stream_graph(
    initial_state: VaultState, request: Request, *,
    conversation_id: str | None = None, conversation_created: bool = False,
    user_id: str | None = None,
) -> AsyncIterator[str]:
    async with aclosing(_ask_events(
        initial_state, request, conversation_id=conversation_id,
        conversation_created=conversation_created, user_id=user_id,
    )) as events:
        async for name, payload in events:
            yield _sse(name, payload)


@observe_answers
async def _ask_events(
    initial_state: VaultState,
    request: Request,
    *,
    conversation_id: str | None = None,
    conversation_created: bool = False,
    user_id: str | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    assert compiled_graph is not None

    # One id per request so concurrent questions stay separable in a shared
    # log file. Short enough to grep by eye.
    trace_id = uuid.uuid4().hex[:12]
    # The answer path is bound too, even though the instrumentation was added
    # for the reviewer. Both flows queue on the same Claude semaphore, so a
    # review whose queue_wait_ms is large is usually waiting behind a question,
    # and that is only visible if the question's calls are in the log as well.
    # Filter them apart on the "flow" field.
    set_trace(trace_id, "ask")
    started_at = time.perf_counter()
    # Wall time from the end of the previous node to the end of this one.
    # LangGraph reports updates as nodes finish, which is the only boundary
    # available from outside the graph.
    stage_started_at = started_at
    stage_latency_ms: dict[str, int] = {}
    final_answer = ""
    state_snapshot: dict[str, Any] = dict(initial_state)
    # Which corpus this turn came from, stored with the answer so the
    # transcript can keep a local turn out of the planner's history.
    source = str(initial_state.get("source") or DEFAULT_SOURCE)
    # A command's route is fixed by the command. The corpus path's is decided
    # after evaluation, below, and stays "unknown" if the answer ends first.
    if source in LOCAL_SOURCES:
        record_answer_path("local")
    log_vault_state(
        logger,
        operation="graph_started",
        state=state_snapshot,
        trace_id=trace_id,
    )

    # First, before any work. The browser needs the id to put the answer in the
    # right place, and it needs it even if the graph then fails: the question is
    # already stored, so a conversation exists whether or not this turn
    # produces anything.
    if conversation_id is not None:
        yield ("conversation", {
            "conversation_id": conversation_id,
            "created": conversation_created,
        })

    # Collected as the stream runs so the stored answer is exactly what the
    # browser was shown, rather than a second rendering of it. The token list
    # matters on the paths where the graph never returns a final answer: a
    # disconnect halfway through should store the half that was delivered.
    streamed_sources: list[dict] = []
    streamed_text: list[str] = []

    # Only the question that created the conversation renames it. A follow-up
    # is planned too, and renaming the thread after every turn would move a
    # row in the sidebar each time someone asked "and the second one?".
    retitle_pending = conversation_created and conversation_id is not None

    try:
        async for graph_event in compiled_graph.astream(
            initial_state,
            stream_mode=["updates", "custom"],
            version="v2",
            # Stop before the indexing node. Everything the person asked for
            # has been streamed by the time `final_stream` finishes, but the
            # graph then indexes whatever the web fallback fetched, which
            # embeds pages and takes minutes. `done` is what releases the
            # composer, so waiting for that made the browser unusable until
            # the indexing it does not care about had finished. Indexing runs
            # after the answer instead, through _index_external_pages.
            #
            # The same interrupt is on the Slack route (4c8533d) for the same
            # reason. This is that fix on the streaming path.
            interrupt_after=["final_stream"],
        ):
            if await request.is_disconnected():
                raise asyncio.CancelledError

            event_type = graph_event.get("type")
            event_data = graph_event.get("data")

            if event_type == "custom" and isinstance(event_data, dict):
                name = event_data.get("event")
                payload = event_data.get("data")

                if name in GRAPH_EVENT_TYPES and isinstance(payload, dict):
                    if name == "sources":
                        found = payload.get("sources")
                        if isinstance(found, list):
                            streamed_sources = found
                    elif name == "token":
                        text = payload.get("text")
                        if isinstance(text, str):
                            streamed_text.append(text)
                    yield (name, payload)

            elif event_type == "updates" and isinstance(event_data, dict):
                for node_name, node_update in event_data.items():
                    # The interrupt above surfaces here as a node that never
                    # ran. Timing or merging it would put a stage nobody
                    # executed into the latency record and the state snapshot.
                    if node_name == "__interrupt__":
                        continue
                    if isinstance(node_update, dict):
                        now = time.perf_counter()
                        duration_ms = round((now - stage_started_at) * 1000)
                        stage_started_at = now
                        stage_latency_ms[node_name] = duration_ms

                        # The answer graph is timed from out here rather than
                        # from inside each node. Its eight nodes already report
                        # their durations through this loop, and the expensive
                        # work inside them (retrieval, Claude, Ollama) writes
                        # its own lines, so instrumenting each node as well
                        # would only restate what these two already say.
                        log_timing(
                            "stage",
                            stage=node_name,
                            total_ms=duration_ms,
                            status="ok",
                        )

                        merge_state_update(state_snapshot, node_update)
                        log_vault_state(
                            logger,
                            operation=f"{node_name}_completed",
                            state=state_snapshot,
                            trace_id=trace_id,
                            duration_ms=duration_ms,
                        )
                        # The test route_evaluation applies to this node's
                        # result, read at the moment it applies. The answer's
                        # latency target follows it: 15 s internal, 40 s once
                        # the web is searched.
                        if node_name == "collect_missing":
                            record_answer_path(
                                "deep_search"
                                if state_snapshot.get("missing_information")
                                else "internal"
                            )
                        answer = node_update.get("final_answer")
                        if isinstance(answer, str):
                            final_answer = answer

                        # A new conversation is named after the planner's
                        # standalone reading of its first question, which says
                        # what the thread is about better than the words typed.
                        if node_name == "plan" and retitle_pending:
                            retitle_pending = False
                            title = await _retitle(
                                conversation_id,
                                user_id,
                                node_update.get("contextualized_question"),
                            )
                            if title:
                                yield ("title", {
                                    "conversation_id": conversation_id,
                                    "title": title,
                                })

        total_ms = round((time.perf_counter() - started_at) * 1000)
        log_timing(
            "query",
            total_ms=total_ms,
            queries=len(state_snapshot.get("planned_queries", []) or []),
            evidence=len(state_snapshot.get("evidence", []) or []),
            external=len(state_snapshot.get("external_reviews", []) or []),
            answer_chars=len(final_answer),
            status="ok",
        )
        log_vault_state(
            logger,
            operation="graph_completed",
            state=state_snapshot,
            trace_id=trace_id,
            duration_ms=total_ms,
        )
        log_query_summary(
            logger,
            trace_id=trace_id,
            state=state_snapshot,
            stage_latency_ms=stage_latency_ms,
            total_ms=total_ms,
        )
        if conversation_id is not None:
            await asyncio.to_thread(
                _record_answer,
                conversation_id,
                answer=final_answer or "".join(streamed_text),
                sources=streamed_sources,
                latency_ms=total_ms,
                source=source,
            )

        # Scheduled before `done`, because `done` closes the connection: the
        # client cancels its reader on it, and anything still owned by this
        # request would be cancelled with it.
        _index_external_pages(state_snapshot.get("external_reviews") or [], trace_id)

        yield ("done", {
            "answer": final_answer,
            "latency_ms": {**stage_latency_ms, "total": total_ms},
        })
    except asyncio.CancelledError:
        # A disconnect is still a query worth accounting for.
        log_timing(
            "query",
            total_ms=round((time.perf_counter() - started_at) * 1000),
            status="cancelled",
        )
        log_query_summary(
            logger,
            trace_id=trace_id,
            state=state_snapshot,
            stage_latency_ms=stage_latency_ms,
            total_ms=round((time.perf_counter() - started_at) * 1000),
            error="client_disconnected",
        )
        # Detached, not awaited. This task is being cancelled, so awaiting
        # anything here would be cancelled too and the partial answer lost. The
        # write is small and the loop outlives this generator.
        if conversation_id is not None and streamed_text:
            _persist_detached(
                conversation_id,
                answer="".join(streamed_text),
                sources=streamed_sources,
                latency_ms=round((time.perf_counter() - started_at) * 1000),
                error="client_disconnected",
                source=source,
            )
        raise
    except Exception as exc:
        logger.exception("Graph execution failed trace=%s", trace_id)
        log_timing(
            "query",
            total_ms=round((time.perf_counter() - started_at) * 1000),
            status="error",
            error=type(exc).__name__,
        )
        log_query_summary(
            logger,
            trace_id=trace_id,
            state=state_snapshot,
            stage_latency_ms=stage_latency_ms,
            total_ms=round((time.perf_counter() - started_at) * 1000),
            error=type(exc).__name__,
        )
        # Whatever was delivered before it broke, marked as incomplete. Nothing
        # is stored when nothing was delivered: an empty assistant turn renders
        # as the system having said nothing rather than having failed, and the
        # question above it already tells the story.
        if conversation_id is not None:
            await asyncio.to_thread(
                _record_answer,
                conversation_id,
                answer="".join(streamed_text),
                sources=streamed_sources,
                latency_ms=round((time.perf_counter() - started_at) * 1000),
                error=type(exc).__name__,
                source=source,
            )

        yield ("error", {
            "message": "Unable to answer right now.",
            "code": "graph_failed",
        })


# --------------------------------------------------- work nobody waits for

# Background tasks, held so they are not collected mid-run.
#
# asyncio keeps only a weak reference to a running task. A task nobody holds
# can be garbage collected while it is still running, which shows up as work
# that silently stops halfway. The done callback removes it again, so this set
# never grows.
_background: set[asyncio.Task[Any]] = set()

#: How long shutdown waits for background work before giving up on it.
SHUTDOWN_DRAIN_SECONDS = 20


def _index_external_pages(reviews: list[Any], trace_id: str) -> None:
    """Index the pages behind an external answer, after the answer.

    This used to be the last node of the answer graph, which put it inside the
    request: the reader's answer was already on screen and the browser stayed
    busy for the fetch, the embed and the database write, because the graph had
    not drained yet. Nobody is waiting for this. Moving it out is what lets the
    stream say "finished" when the answer is finished.

    It also stops being cancelled by a reader who closes the tab. The pages
    were fetched and reviewed at some cost, and they are worth the same to the
    corpus whether or not the person who caused it is still watching.

    Fire and forget by design. A failure here loses an index write and nothing
    else: the answer was already delivered, and the same page will be offered
    again by the next question that needs it.
    """
    if not reviews:
        return

    task = asyncio.create_task(_ingest_external(reviews, trace_id))
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _ingest_external(reviews: list[Any], trace_id: str) -> None:
    # Its own flow on the same trace, so the indexing that followed a question
    # can be found from the question's own log lines.
    set_trace(trace_id, "ingest")

    try:
        with timed("stage", stage="ingestion", pages=len(reviews)) as line:
            # The pipeline is synchronous and blocking, so it runs on a worker
            # thread rather than on the event loop serving other requests.
            line["chunks"] = await asyncio.to_thread(
                ingest_external_evidence, reviews
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Background ingestion failed trace=%s", trace_id)
        log_timing(
            "stage",
            stage="ingestion",
            status="error",
            error=type(exc).__name__,
        )


# ----------------------------------------------------------------- /upload


async def _read_within(upload: UploadFile, ceiling: int) -> bytes | None:
    """The file's bytes, or None when it is larger than `ceiling`.

    Starlette spools an UploadFile past 1 MB to a temporary file, so the bytes
    are on disk either way. What `await upload.read()` with no argument does
    is pull all of them into memory first and check the ceiling second, which
    is how all three upload routes were written. On a machine whose API unit
    is capped at 2.5 GB, one large upload from a signed-in consultant was
    enough to have the process killed.

    Reading one byte past the ceiling is all any caller needs: it is over, or
    it is not. None rather than an exception, because what to do about it is
    the caller's decision and the bound is not.
    """
    collected = bytearray()
    while True:
        block = await upload.read(64 * 1024)
        if not block:
            return bytes(collected)
        collected.extend(block)
        if len(collected) > ceiling:
            return None


@app.post("/api/upload")
async def upload(
    file: UploadFile,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    # Its own flow and its own trace, so the parse line this produces can be
    # told apart from the ones a review's intake produces.
    set_trace(uuid.uuid4().hex[:12], "upload")

    if not file.filename:
        return JSONResponse({"error": "No filename"}, status_code=400)

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        return JSONResponse(
            {"error": f"Unsupported file type: {ext}"},
            status_code=400,
        )

    content = await _read_within(file, MAX_UPLOAD_BYTES)
    if content is None:
        return JSONResponse(
            {"error": f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"},
            status_code=400,
        )

    try:
        # pypdf and python-docx are synchronous and can take seconds on a large
        # file. Off the event loop, or every other in-flight answer stalls.
        parsed = await asyncio.to_thread(
            document_parser.parse,
            file.filename,
            content,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        # The extension, not the name (FR-30). The traceback names the
        # extractor that raised, which is what an operator needs.
        logger.exception("Failed to parse an uploaded %s", ext)
        return JSONResponse(
            {"error": "The file could not be read. It may be corrupt or password protected."},
            status_code=422,
        )

    # A scanned PDF with no text layer parses without raising and yields
    # nothing. Saying so beats handing the planner an empty document and
    # letting it answer from the question alone.
    if not parsed.content.strip():
        return JSONResponse(
            {"error": "No readable text was found in this file."},
            status_code=422,
        )

    # Type and size, never the name (FR-30): an uploaded file is usually
    # client work and its name is usually the client. The same rule the
    # ClickUp poll and the review stages follow.
    logger.info(
        "Parsed upload type=%s chars=%d bytes=%d",
        parsed.file_type,
        len(parsed.content),
        len(content),
    )

    return JSONResponse({
        "status": "parsed",
        "name": parsed.name,
        "file_type": parsed.file_type,
        "content": parsed.content,
        "metadata": parsed.metadata,
        "size": len(content),
    })

# response_model=None because the annotation below is a union of two Response
# subclasses. FastAPI reads a return annotation as a response model, special
# cases a single Response subclass, and cannot build a schema for a union of
# them, so importing this module raised at decoration time. The union is the
# accurate description of what this returns and is kept.
@app.post("/api/review", response_model=None)
async def review(
    files: list[UploadFile] = File(...),
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> StreamingResponse | JSONResponse:
    """Review an arbitrary set of uploaded documents.

    Files are expanded, parsed and identified before the stream opens, so a
    request that cannot be processed answers with a status code instead of an
    error inside an SSE body the client has already started reading. A single
    unreadable file is not that case: it is reported in the result and the rest
    of the review runs.
    """
    if review_graph is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    uploads: list[tuple[str, bytes]] = []

    for upload in files:
        if not upload.filename:
            return JSONResponse(
                {"error": "Every uploaded file needs a filename."},
                status_code=400,
            )
        # Bounded by the whole request's ceiling rather than one file's, so
        # every request `collect_documents` would have accepted is read in
        # full and its messages keep their exact byte counts. A request past
        # the total is refused here instead of after it is in memory, which is
        # what the check below did.
        data = await _read_within(upload, REVIEW_MAX_TOTAL_BYTES)
        if data is None:
            return JSONResponse(
                {"error": (
                    f"The upload is more than the {REVIEW_MAX_TOTAL_BYTES} "
                    "bytes allowed."
                )},
                status_code=400,
            )
        uploads.append((upload.filename, data))

    # Minted here rather than in the stream, and bound before intake, so the
    # parse and intake lines produced before the graph starts carry the same
    # trace id as the stages that follow them.
    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "review")

    try:
        documents, failures = await asyncio.to_thread(collect_documents, uploads)
    except IntakeError as exc:
        # The request as a whole is unusable: nothing to review, or a safety
        # limit breached. Both are the caller's to fix.
        return JSONResponse({"error": str(exc)}, status_code=400)

    logger.info(
        "review accepted: %d document(s), %d unreadable file(s)",
        len(documents),
        len(failures),
    )

    initial_state: ReviewState = {
        "documents": documents,
        "failures": failures,
        "analyses": [],
    }

    return StreamingResponse(
        _stream_review(initial_state, documents, failures, trace_id),
        media_type="text/event-stream",
        headers=_stream_headers(),
    )


async def _stream_review(
    initial_state: ReviewState,
    documents: list[ReviewDocument],
    intake_failures: list[DocumentFailure],
    trace_id: str,
) -> AsyncIterator[str]:
    """Run the review graph and forward its events.
    Deliberately a sibling of _stream_graph rather than a generalisation of it.
    Unifying them means editing the answer path, and that is worth doing once
    both loops exist and are covered, not while adding the second one.
    """
    assert review_graph is not None

    # Rebound rather than assumed. The endpoint bound this id already, but the
    # response body is iterated from a task Starlette creates, and binding it
    # again here costs nothing and removes the assumption.
    #
    # Bound rather than passed down: the graph nodes and the Claude process
    # manager are several layers below and would each need a parameter they
    # otherwise have no use for, while a context variable reaches all of them,
    # including LangGraph's worker thread for synchronous nodes and anything
    # run through asyncio.to_thread. See timing.set_trace.
    set_trace(trace_id, "review")
    started_at = time.perf_counter()
    analyses: list[DocumentAnalysis] = []
    document_reviews: list[DocumentReview] = []
    failures: list[DocumentFailure] = list(intake_failures)
    cross_document_review: CrossDocumentReview | None = None
    final_review = ""
    synthesis: ReviewSynthesis | None = None
    # Held so the payload can be rehydrated. Everything the graph produced is
    # still sanitized at this point, and this is the last stop before a person
    # reads it.
    registry: EntityRegistry | None = None

    try:
        async for graph_event in review_graph.astream(
            initial_state,
            stream_mode=["updates", "custom"],
            version="v2",
        ):
            event_type = graph_event.get("type")
            event_data = graph_event.get("data")

            if event_type == "custom" and isinstance(event_data, dict):
                name = event_data.get("event")
                payload = event_data.get("data")

                if name in GRAPH_EVENT_TYPES and isinstance(payload, dict):
                    # Stages also go to the log. A review runs for minutes and
                    # wrote nothing between "accepted" and "finished", so the
                    # log looked frozen and there was no way to tell a slow run
                    # from a stuck one. Tokens are deliberately not logged:
                    # they are the review text, and it belongs in the response
                    # rather than in a file on disk.
                    if name == "stage":
                        stage = payload.get("stage")
                        message = payload.get("message")
                        if isinstance(stage, str) and stage in LOGGABLE_REVIEW_STAGES:
                            logger.info(
                                "ReviewStage trace=%s %s",
                                trace_id,
                                message if isinstance(message, str) else stage,
                            )
                        elif isinstance(stage, str):
                            # The progress signal without the message, because
                            # this stage's message quotes the document.
                            logger.info("ReviewStage trace=%s %s", trace_id, stage)

                    yield _sse(name, payload)

            elif event_type == "updates" and isinstance(event_data, dict):
                for node_update in event_data.values():
                    if not isinstance(node_update, dict):
                        continue

                    if isinstance(node_update.get("analyses"), list):
                        analyses = node_update["analyses"]

                    if isinstance(node_update.get("document_reviews"), list):
                        document_reviews = node_update["document_reviews"]

                    cross_review_update = node_update.get("cross_document_review")

                    if isinstance(cross_review_update, CrossDocumentReview):
                        cross_document_review = cross_review_update

                    if isinstance(node_update.get("failures"), list):
                        failures = node_update["failures"]

                    if isinstance(node_update.get("entity_registry"), EntityRegistry):
                        registry = node_update["entity_registry"]

                    if isinstance(node_update.get("final_review"), str):
                        final_review = node_update["final_review"]

                    if isinstance(
                        node_update.get("review_synthesis"), ReviewSynthesis
                    ):
                        synthesis = node_update["review_synthesis"]

        total_ms = round((time.perf_counter() - started_at) * 1000)

        # The roof over every other timing line. Read the stage lines that
        # share this trace id to see which part of it the time went to.
        log_timing(
            "review",
            total_ms=total_ms,
            documents=len(documents),
            analysed=len(analyses),
            failed=len(failures),
            document_reviews=len(document_reviews),
            cross_document=cross_document_review is not None,
            review_chars=len(final_review),
            status="ok",
        )

        logger.info(
            "ReviewSummary %s",
            json.dumps(
                {
                    "trace_id": trace_id,
                    "documents": len(documents),
                    "analysed": len(analyses),
                    "failed": len(failures),
                    "items": sum(len(item.items) for item in analyses),
                    "information_needs": sum(
                        len(item.information_needs) for item in analyses
                    ),
                    "latency_ms": total_ms,
                },
                ensure_ascii=False,
            ),
        )

        yield _sse(
            "done",
            _review_payload(
                documents,
                analyses,
                document_reviews,
                cross_document_review,
                failures,
                final_review,
                synthesis,
                registry,
                total_ms,
            ),
        )

    except asyncio.CancelledError:
        # The browser went away. Still worth a line: an abandoned review looks
        # exactly like a hung one unless the log says which it was.
        log_timing(
            "review",
            total_ms=round((time.perf_counter() - started_at) * 1000),
            documents=len(documents),
            analysed=len(analyses),
            status="cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("Review failed trace=%s", trace_id)
        log_timing(
            "review",
            total_ms=round((time.perf_counter() - started_at) * 1000),
            documents=len(documents),
            analysed=len(analyses),
            status="error",
            error=type(exc).__name__,
        )
        yield _sse("error", {
            "message": "Unable to complete the review.",
            "code": "review_failed",
        })


def _review_payload(
    documents: list[ReviewDocument],
    analyses: list[DocumentAnalysis],
    document_reviews: list[DocumentReview],
    cross_document_review: CrossDocumentReview | None,
    failures: list[DocumentFailure],
    final_review: str,
    synthesis: ReviewSynthesis | None,
    registry: EntityRegistry | None,
    total_ms: int,
) -> dict[str, Any]:
    """The structured result.

    Identity, provenance, what was extracted and what could not be read. The
    document text is not repeated: the client sent it and holding a second copy
    in the response only makes the payload large.
    """
    by_id = {document.document_id: document for document in documents}

    def show(value: str | None) -> str | None:
        """Put real names back into text a person will read.

        Called only here. Everything above this line is still sanitized,
        because everything above this line could still be sent to a model or a
        search engine.

        The rule for what needs it: every string in this payload that was
        derived from document text has been through substitution and therefore
        has to come back through here. That includes the locators. A worksheet
        is named after the client often enough that `Sheet!G4` becomes
        `[[PROJECT_1]]!G4`, and a location the reader cannot find in their own
        file is worse than no location at all.

        What does not need it: identifiers the backend minted itself
        (`document_id`, `segment_id`), validated enumerations (`severity`,
        `status`, `file_type`), and provenance, which is taken from the upload
        before anything is sanitized. Passing those through would be harmless
        but would blur the distinction, so they are left alone deliberately.
        """
        if value is None or registry is None:
            return value
        return registry.restore(value)

    return {
        "documents": [
            {
                "document_id": document.document_id,
                "name": show(document.name),
                "file_type": document.file_type,
                "segment_count": len(document.parsed.segments),
                "provenance": _provenance_payload(document.provenance),
            }
            for document in documents
        ],
        "analyses": [
            {
                "document_id": analysis.document_id,
                "document_name": show(analysis.document_name),
                "summary": show(analysis.summary),
                "items": [
                    {
                        "kind": show(item.kind),
                        "text": show(item.text),
                        "segment_id": item.segment_id,
                        "locator": show(item.locator),
                    }
                    for item in analysis.items
                ],
                "information_needs": [
                    {
                        "question": show(need.question),
                        "why": show(need.why),
                        "research_query": show(need.research_query),
                        "segment_id": need.segment_id,
                        "locator": show(need.locator),
                    }
                    for need in analysis.information_needs
                ],
            }
            for analysis in analyses
        ],
        "failures": [
            {
                "name": show(failure.name),
                "stage": failure.stage,
                "error": show(failure.error),
                "document_id": failure.document_id,
                "provenance": _provenance_payload(
                    failure.provenance
                    or (
                        by_id[failure.document_id].provenance
                        if failure.document_id in by_id
                        else None
                    )
                ),
            }
            for failure in failures
        ],
        "counts": {
            "documents": len(documents),
            "analysed": len(analyses),
            "failed": len(failures),
            "items": sum(len(item.items) for item in analyses),
            "information_needs": sum(
                len(item.information_needs) for item in analyses
            ),
        },
        "document_reviews": [
        {
            "document_id": review.document_id,
            "document_name": show(review.document_name),
            "findings": [
                {
                    "finding_id": finding.finding_id,
                    "category": show(finding.category),
                    "severity": finding.severity,
                    "status": finding.status,
                    "summary": show(finding.summary),
                    "recommendation": show(finding.recommendation),
                    "segment_ids": finding.segment_ids,
                    "evidence": _evidence_payload(finding.evidence, show),
                }
                for finding in review.findings
            ],
        }
        for review in document_reviews
    ],
    "cross_document_review": (
    {
        "findings": [
            {
                "finding_id": finding.finding_id,
                "category": show(finding.category),
                "severity": finding.severity,
                "status": finding.status,
                "summary": show(finding.summary),
                "recommendation": show(finding.recommendation),
                "segment_ids": finding.segment_ids,
                "evidence": _evidence_payload(finding.evidence, show),
            }
            for finding in cross_document_review.findings
        ],
        "new_information_needs": [
            {
                "question": show(need.question),
                "why": show(need.why),
                "research_query": show(need.research_query),
                "segment_id": need.segment_id,
                "locator": show(need.locator),
            }
            for need in cross_document_review.new_information_needs
        ],
    }
    if cross_document_review is not None
    else None
    ),
        # Restored here, and only here. The final stage used to substitute
        # names back while streaming, which stopped being possible when its
        # output became JSON: a real name containing a quote would break the
        # parse. Everything now arrives sanitized and is restored at this one
        # boundary, which is also the rule the rest of this payload follows.
        "final_review": show(final_review),
        # The top of the review. Optional in the payload because a run that
        # died before the final stage still has findings worth showing, and a
        # client that receives no synthesis falls back to the findings list
        # rather than to an error.
        "synthesis": (
            {
                "executive_summary": show(synthesis.executive_summary),
                "readiness": synthesis.readiness,
                "readiness_rationale": show(synthesis.readiness_rationale),
                # "model" or "derived". Surfaced rather than hidden: a reader
                # deciding whether to trust a verdict should know whether it
                # was written or assembled from the severity counts.
                "source": synthesis.source,
                "action_items": [
                    {
                        "action_id": item.action_id,
                        "title": show(item.title),
                        "priority": item.priority,
                        "why_it_matters": show(item.why_it_matters),
                        "what_to_change": show(item.what_to_change),
                        "finding_ids": item.finding_ids,
                        "document_ids": item.document_ids,
                    }
                    for item in synthesis.action_items
                ],
            }
            if synthesis is not None
            else None
        ),
        "latency_ms": {"total": total_ms},
    }


def _evidence_payload(evidence: Any, show: Any) -> list[dict[str, Any]]:
    """What a finding was grounded in, for the reader who wants to check.

    Titles come from fetched pages and internal chunks rather than from the
    uploaded documents, so they should not contain placeholders. They go
    through `show` anyway: this is the last stop, and a field that skips it
    because it "should not need it" is exactly how the locators were missed.
    """
    return [
        {
            "source": item.source,
            "title": show(item.title),
            "url": item.url,
        }
        for item in evidence
    ]


def _provenance_payload(provenance: Any) -> dict[str, Any] | None:
    if provenance is None:
        return None
    return {
        "origin": provenance.origin,
        "archive_name": provenance.archive_name,
        "internal_path": provenance.internal_path,
    }


# ---------------------------------------------------------------- helpers


# Detached persistence tasks, held so the event loop does not garbage collect a
# write that is still in flight. Discarded by the done callback below.
_pending_writes: set[asyncio.Task] = set()


def _record_answer(
    conversation_id: str,
    *,
    answer: str,
    sources: list[dict],
    latency_ms: int,
    error: str | None = None,
    source: str = DEFAULT_SOURCE,
) -> None:
    """Store the assistant's turn. Never raises.

    A transcript that could not be written must not turn an answer the person
    already read into an error. The failure goes to the log, where an operator
    can see that history is not being kept.
    """
    try:
        conversation_service.record_answer(
            conversation_id,
            answer=answer,
            sources=sources,
            model=GENERATION_MODEL if GENERATION_BACKEND == "ollama" else GENERATION_BACKEND,
            latency_ms=latency_ms,
            error=error,
            source=source,
        )
    except Exception:
        logger.exception("Could not record the answer for %s", conversation_id)


# Process slots for query expansion. It never queued before, and it runs on
# every plain question, so it keeps slots of its own rather than sharing
# CLAUDE_MAX_CONCURRENCY with reviews and proposals.
QUERY_EXPANSION_CONCURRENCY = 4
# The retriever's own expansion timeout, unchanged by the move.
QUERY_EXPANSION_TIMEOUT_SECONDS = 120.0


def _query_expander(client: ClaudeClient) -> Callable[[str], str]:
    """Expansion as the retriever wants it: a prompt in, the keywords out.

    Through `stream`, because retrieval is synchronous and may already be on
    an event loop's thread, where running the async path would fail.
    """

    def expand(prompt: str) -> str:
        return "".join(
            client.stream(
                ClaudeRequest(
                    prompt, "query_expansion", QUERY_EXPANSION_TIMEOUT_SECONDS
                )
            )
        )

    return expand


async def _retitle(
    conversation_id: str | None, user_id: str | None, question: object
) -> str | None:
    """Rename a new conversation from the plan, or leave the browser's title.

    A title is decoration, so a failure here is logged and the answer carries
    on. The title itself is never logged: it restates the question (FR-30).
    """
    if conversation_id is None or user_id is None:
        return None
    try:
        return await asyncio.to_thread(
            conversation_service.retitle_from_plan, conversation_id, user_id, question
        )
    except Exception:
        logger.exception("Could not retitle conversation %s", conversation_id)
        return None


def _local_model_server(claude_client: object, ollama_model: str) -> ModelServer:
    """The model for anything built from ClickUp material.

    Claude or Ollama by LOCAL_GENERATION_BACKEND. Claude always sits behind
    the sanitization gate. Without the GLiNER weights on this machine the gate
    refuses every prompt, which is said at ERROR on start rather than
    discovered on the first question.
    """
    if LOCAL_GENERATION_BACKEND == "claude":
        if not encoder_available():
            logger.error(
                "LOCAL_GENERATION_BACKEND=claude but the GLiNER sanitizer is not "
                "installed or its weights are not cached: every /clickup, "
                "/comments and /attachment answer will refuse to send."
            )
        if client_names.count == 0:
            logger.warning(
                "No client-name list (SANITIZER_CLIENT_NAMES_FILE is unset, "
                "missing or empty): a client named like a tool or in ordinary "
                "words reaches Claude unredacted."
            )
        return SanitizingServer(
            ClaudeGeneration(client=claude_client),  # type: ignore[arg-type]
            ner_detector,
        )

    if LOCAL_GENERATION_BACKEND != "ollama":
        logger.warning(
            "LOCAL_GENERATION_BACKEND=%r is not a backend; using ollama.",
            LOCAL_GENERATION_BACKEND,
        )
    return OllamaServer(model=ollama_model)



def _persist_detached(conversation_id: str, **kwargs: object) -> None:
    """Write an answer without waiting for it, for the cancellation path."""
    try:
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(_record_answer, conversation_id, **kwargs)  # type: ignore[arg-type]
        )
    except RuntimeError:
        # No running loop. Nothing to do and nothing worth failing over.
        return

    _pending_writes.add(task)
    task.add_done_callback(_pending_writes.discard)


def _document_from_payload(payload: object) -> ParsedDocument | None:
    """Rebuild a ParsedDocument from an /ask body, or None if it is unusable.

    Tolerant on purpose: an attachment that arrives malformed drops back to a
    normal question rather than failing the whole request, and unknown fields
    are ignored so a future client can send more without breaking this one.
    """
    if not isinstance(payload, dict):
        return None

    name = payload.get("name")
    file_type = payload.get("file_type")
    content = payload.get("content")

    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(file_type, str) or not file_type.strip():
        return None
    if not isinstance(content, str) or not content.strip():
        return None

    metadata = payload.get("metadata")

    return ParsedDocument(
        name=name,
        file_type=file_type,
        content=content,
        metadata=metadata if isinstance(metadata, dict) else {},
    )


def _sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _error_stream(message: str, code: str) -> StreamingResponse:
    """A one-event SSE response carrying an error, for refusals before the graph runs."""
    return StreamingResponse(
        iter([_sse("error", {"message": message, "code": code})]),
        media_type="text/event-stream",
        headers=_stream_headers(),
    )


def _stream_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }


# ------------------------------------------------------------- /build-proposal


@app.post("/api/proposal/start", response_model=None)
async def proposal_start(
    files: list[UploadFile] = File(default=[]),
    message: str = Form(default=""),
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    """Open a proposal, optionally from an uploaded brief.

    Deliberately not SSE. A turn is one Claude call and produces a structure
    rather than a stream, so there is nothing to stream and a plain response is
    less machinery on both sides. Section generation in M4 is the stage that
    genuinely streams, and SSE arrives with it.
    """
    if proposal_service is None or discovery_service is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")

    uploads: list[tuple[str, bytes]] = []

    for upload in files:
        if not upload.filename:
            return JSONResponse(
                {"error": "Every uploaded file needs a filename."},
                status_code=400,
            )
        # The brief goes through the same intake ceilings as a review.
        data = await _read_within(upload, REVIEW_MAX_TOTAL_BYTES)
        if data is None:
            return JSONResponse(
                {"error": (
                    f"The upload is more than the {REVIEW_MAX_TOTAL_BYTES} "
                    "bytes allowed."
                )},
                status_code=400,
            )
        uploads.append((upload.filename, data))

    try:
        documents, failures = await asyncio.to_thread(collect_brief, uploads)
    except IntakeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    logger.info(
        "proposal started trace=%s brief=%d unreadable=%d",
        trace_id,
        len(documents),
        len(failures),
    )

    state = ProposalState(
        proposal_id=f"prop_{uuid.uuid4().hex[:12]}",
        slots=initial_slots(),
        failures=failures,
    )

    registry: EntityRegistry | None = None

    if documents:
        # The brief is read once, here, and then dropped. What it settled is in
        # the ledger with a locator each; the document itself has no further
        # reader and carrying it into the browser would move an entire RFP over
        # the wire on every subsequent turn.
        extraction = await proposal_service.extract_facts(
            documents, state.slots
        )
        registry = extraction.registry

        state = replace(
            state,
            facts=_restore_facts(extraction.facts, registry),
            brief=[
                BriefRef(
                    document_id=document.document_id,
                    name=document.name,
                    file_type=document.file_type,
                    segments=len(document.parsed.segments),
                    facts_found=extraction.per_document.get(document.document_id, 0),
                )
                for document in documents
            ],
            failures=[*failures, *extraction.failures],
            known_entities=entities_from_registry(registry),
        )

    return await _proposal_turn(state, message, trace_id)


@app.post("/api/proposal/turn", response_model=None)
async def proposal_turn(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    """One answer in, the next questions out.

    The whole state arrives with the request and leaves with the response. The
    server keeps nothing, which is what lets the placeholder mapping die with
    each call. See ADR-002.
    """
    if discovery_service is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    message = payload.get("message")
    message = message if isinstance(message, str) else ""

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")

    return await _proposal_turn(state, message, trace_id)


async def _proposal_turn(
    state: ProposalState,
    message: str,
    trace_id: str,
) -> JSONResponse:
    """Run one turn and answer with the new state.

    Shared by both endpoints because starting a proposal is a turn with an
    empty ledger; the only difference is whether a brief was read first.
    """
    assert discovery_service is not None

    started = time.perf_counter()

    try:
        result = await discovery_service.take_turn(state, message)
    except Exception as exc:
        logger.exception("Proposal turn failed trace=%s", trace_id)
        log_timing(
            "proposal",
            total_ms=round((time.perf_counter() - started) * 1000),
            turn=state.turn,
            status="error",
            error=type(exc).__name__,
        )
        return JSONResponse(
            {
                "error": "Unable to continue the proposal.",
                "code": "proposal_turn_failed",
                # The state is returned unchanged so a failed turn costs the
                # turn rather than the proposal. The browser can retry from
                # exactly where it was.
                "state": state_to_dict(state),
            },
            status_code=502,
        )

    new_state = result.state
    total_ms = round((time.perf_counter() - started) * 1000)

    log_timing(
        "proposal",
        total_ms=total_ms,
        turn=new_state.turn,
        facts=len(new_state.facts),
        questions=len(result.questions),
        blocking=len(blocking_slots(new_state)),
        plan_ready=is_plan_ready(new_state),
        status="ok",
    )

    return JSONResponse({
        "state": state_to_dict(new_state),
        "questions": [
            {"slot_id": question.slot_id, "text": question.text}
            for question in result.questions
        ],
        "progress": _proposal_progress(new_state),
        "latency_ms": {"total": total_ms},
    })


def _restore_facts(facts: list[Fact], registry: EntityRegistry) -> list[Fact]:
    """Real names back into extracted values.

    The last point before the ledger is handed to the browser, and the first
    point at which no further model call will see it. Same rule as the
    reviewer's payload, applied one stage earlier because the proposal's state
    IS the thing a person reads.
    """
    return [
        replace(fact, value=registry.restore(fact.value)) for fact in facts
    ]


@app.post("/api/proposal/draft", response_model=None)
async def proposal_draft(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    """Vault proposes an answer for one slot the consultant did not have.

    Refused unless that slot is draftable, has been asked about, and is still
    unanswered. The list is published on every turn as `progress.draftable`,
    so a refusal here means the client asked for something it was told it
    could not have.
    """
    if draft_service is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    slot_id = payload.get("slot_id")
    if not isinstance(slot_id, str) or not slot_id.strip():
        return JSONResponse({"error": "A slot_id is required."}, status_code=400)

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")
    started = time.perf_counter()

    try:
        new_state, result = await draft_service.draft(state, slot_id.strip())
    except NotDraftable as exc:
        # The reason is written to be shown: "that has not been asked about
        # yet" is useful, "400" is not.
        return JSONResponse(
            {"error": str(exc), "code": "not_draftable"}, status_code=409
        )
    except Exception as exc:
        logger.exception("Proposal draft failed trace=%s", trace_id)
        log_timing(
            "proposal",
            total_ms=round((time.perf_counter() - started) * 1000),
            slot_id=slot_id,
            status="error",
            error=type(exc).__name__,
        )
        return JSONResponse(
            {
                "error": "Unable to draft that.",
                "code": "draft_failed",
                "state": state_to_dict(state),
            },
            status_code=502,
        )

    return JSONResponse({
        "state": state_to_dict(new_state),
        "draft": {
            "slot_id": result.slot_id,
            "refused": result.refused,
            "facts": [
                {"fact_id": fact.fact_id, "value": fact.value}
                for fact in result.facts
            ],
            # Shown alongside the draft, not hidden behind it. A statement the
            # evidence contradicted was dropped, and saying so is what makes
            # the ones that survived worth something.
            "claims": [
                {
                    "claim": claim.text,
                    "verdict": claim.verdict,
                    "evidence": [
                        {
                            "source": item.source,
                            "title": item.title,
                            "url": item.url,
                        }
                        for item in claim.evidence
                    ],
                }
                for claim in result.claims
            ],
            "unsettled": result.unsettled,
        },
        "progress": _proposal_progress(new_state),
        "latency_ms": {
            "total": round((time.perf_counter() - started) * 1000)
        },
    })


@app.post("/api/proposal/plan", response_model=None)
async def proposal_plan(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    """What the proposal will say, and what is wrong with it.

    The last cheap moment to notice the scope is wrong. Runs the deterministic
    checklist always, and the contradiction check when there is enough in the
    ledger for two things to disagree.
    """
    if contradiction_check is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")
    started = time.perf_counter()

    risks = list(missing_risks(state))

    unread = unconfirmed_risk(state)
    if unread is not None:
        risks.append(unread)

    # The contradiction check is the only part of this that costs a model
    # call, so a failure inside it loses that check rather than the plan. A
    # plan with a deterministic checklist and no contradiction pass is still
    # worth showing.
    try:
        sanitized, registry, _ = await _sanitize_state(state)
        found = await contradiction_check.run(sanitized)
        risks.extend(_restore_risks(found, registry))
    except Exception as exc:
        logger.warning(
            "contradiction check failed trace=%s (%s)",
            trace_id,
            type(exc).__name__,
        )
        risks.append(
            Risk(
                kind="check_failed",
                severity="low",
                summary="The consistency check could not run.",
                suggestion=(
                    "The rest of this plan is unaffected. Re-open the plan to "
                    "try it again."
                ),
            )
        )

    plan = build_plan(state, risks)
    total_ms = round((time.perf_counter() - started) * 1000)

    log_timing(
        "proposal",
        total_ms=total_ms,
        turn=state.turn,
        entries=len(plan.entries),
        risks=len(plan.risks),
        unread=len(plan.unread),
        ready=plan.ready,
        exportable=plan.exportable,
        status="ok",
    )

    return JSONResponse({
        "plan": {
            "entries": [
                {
                    "slot_id": entry.slot_id,
                    "label": entry.label,
                    "status": entry.status,
                    "commitment": entry.commitment,
                    "all_unread": entry.all_unread,
                    "facts": [
                        {
                            "fact_id": fact.fact_id,
                            "value": fact.value,
                            "origin": fact.origin,
                            "evidence": fact.evidence,
                            "confirmed": fact.confirmed,
                        }
                        for fact in entry.facts
                    ],
                }
                for entry in plan.entries
            ],
            "risks": [
                {
                    "kind": risk.kind,
                    "severity": risk.severity,
                    "summary": risk.summary,
                    "suggestion": risk.suggestion,
                    "slot_ids": risk.slot_ids,
                    "fact_ids": risk.fact_ids,
                }
                for risk in plan.risks
            ],
            "blocking": plan.blocking,
            "recommended": plan.recommended,
            "draftable": plan.draftable,
            "unread": plan.unread,
            "ready": plan.ready,
            "exportable": plan.exportable,
        },
        "progress": _proposal_progress(state),
        "latency_ms": {"total": total_ms},
    })


async def _sanitize_state(state: ProposalState, extra: list[str] | None = None):
    """A placeholder copy of the ledger, and the registry that undoes it.

    The plan's contradiction check is an outbound call like any other, so it
    gets the same treatment: replace on the way out, restore on the way back,
    inside one request.

    `extra` is text that is not in the ledger but is about to be sent with it,
    such as an editing instruction a person typed. It goes through the same
    pass and shares the registry, so a client name mentioned only in the
    instruction gets the same placeholder as one already in the ledger, and one
    restore undoes both. Returned as a third value in the order given.
    """
    registry = EntityRegistry()
    sanitizer = SanitizationService(
        model_server=sanitizer_server,
        registry=registry,
    )
    sanitizer.seed(
        [
            Entity(text=known.text, kind=known.kind, source="carried")
            for known in state.known_entities
        ]
    )

    extra = extra or []
    values = [fact.value for fact in state.facts] + list(extra)

    if not values:
        return state, registry, []

    cleaned = await asyncio.to_thread(
        sanitizer.sanitize_many, values, label=f"proposal {state.proposal_id}"
    )

    split = len(state.facts)

    return (
        replace(
            state,
            facts=[
                replace(fact, value=value)
                for fact, value in zip(state.facts, cleaned[:split])
            ],
        ),
        registry,
        list(cleaned[split:]),
    )


def _restore_risks(risks: list[Risk], registry: EntityRegistry) -> list[Risk]:
    return [
        replace(
            risk,
            summary=registry.restore(risk.summary),
            suggestion=registry.restore(risk.suggestion),
        )
        for risk in risks
    ]


def _proposal_progress(state: ProposalState) -> dict[str, Any]:
    """One shape for progress, so every proposal endpoint reports it the same."""
    return {
        "answered": sum(
            1
            for slot in state.slots
            if slot.kind == "core"
            and slot_status(slot, state.facts) != "empty"
        ),
        "total": sum(1 for slot in state.slots if slot.kind == "core"),
        "blocking": [slot.slot_id for slot in blocking_slots(state)],
        "recommended_gaps": [
            slot.slot_id for slot in recommended_gaps(state)
        ],
        "draftable": [slot.slot_id for slot in draftable_slots(state)],
        "plan_ready": is_plan_ready(state),
        "can_export": can_export(state),
    }


@app.post("/api/proposal/generate", response_model=None)
async def proposal_generate(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> StreamingResponse | JSONResponse:
    """Write the proposal, section by section, streaming as it goes.

    The first proposal stage that genuinely streams. A turn is one call
    producing a structure and had nothing to stream; this is twelve calls
    producing text a person watches arrive, and on the local backend that is
    minutes rather than seconds.
    """
    if section_generator is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    if not is_plan_ready(state):
        # Writing a proposal that is missing a required answer produces a
        # document with a hole in it, and the hole is not visible in the prose.
        return JSONResponse(
            {
                "error": (
                    "Some required answers are still missing, so there is "
                    "nothing to write from yet."
                ),
                "code": "not_ready",
                "blocking": [slot.slot_id for slot in blocking_slots(state)],
            },
            status_code=409,
        )

    # Which sections to rewrite. An empty list means all of them, which is
    # what a first generation is.
    only = payload.get("only")
    only = {item for item in only if isinstance(item, str)} if isinstance(only, list) else None

    # Rewrite instructions from the edit loop, one per section. A note changes
    # how a section reads and never what it commits to; anything that would
    # have changed a commitment was classified as a ledger edit instead and
    # has already moved the fact.
    raw_notes = payload.get("notes")
    notes = (
        {
            key: value.strip()
            for key, value in raw_notes.items()
            if isinstance(key, str) and isinstance(value, str) and value.strip()
        }
        if isinstance(raw_notes, dict)
        else {}
    )

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")

    return StreamingResponse(
        _stream_generation(state, only, trace_id, notes),
        media_type="text/event-stream",
        headers=_stream_headers(),
    )


async def _stream_generation(
    state: ProposalState,
    only: set[str] | None,
    trace_id: str,
    notes: dict[str, str] | None = None,
) -> AsyncIterator[str]:
    """Generate every planned section and forward it as it is written.

    Runs on a worker thread rather than the event loop: the model server is
    blocking, and a twelve-section generation would otherwise hold the loop for
    the whole of it and stall every other request on the machine.
    """
    assert section_generator is not None

    started = time.perf_counter()

    try:
        # The same treatment every outbound call gets, reusing the plan
        # endpoint's helper rather than a second copy of it.
        safe_state, registry, _ = await _sanitize_state(state)

        planned = section_generator.plan(safe_state)

        if only is not None:
            planned = [spec for spec in planned if spec.section_id in only]

        yield _sse("plan", {
            "sections": [
                {
                    "section_id": spec.section_id,
                    "number": spec.number,
                    "title": spec.title,
                    "shape": spec.shape,
                }
                for spec in planned
            ],
        })

        written: list[tuple[str, str]] = []
        sections: list[Any] = []

        for spec in planned:
            yield _sse("section_start", {
                "section_id": spec.section_id,
                "number": spec.number,
                "title": spec.title,
                "shape": spec.shape,
            })

            # The tokens are forwarded through a queue because generation is a
            # blocking call on a worker thread and the SSE loop is async. The
            # alternative, collecting the section and sending it whole, would
            # give a person nothing to watch for the minute it takes.
            queue: asyncio.Queue[str | None] = asyncio.Queue()
            loop = asyncio.get_running_loop()

            def emit(piece: str) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, piece)

            task = asyncio.create_task(
                asyncio.to_thread(
                    section_generator.write,
                    safe_state,
                    spec,
                    written,
                    emit,
                    (notes or {}).get(spec.section_id, ""),
                )
            )

            while True:
                drain = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {drain, task}, return_when=asyncio.FIRST_COMPLETED
                )

                if drain in done:
                    piece = drain.result()
                    # Forwarded sanitized. The client counts and shows it as
                    # liveness; the finished section is restored below and is
                    # what actually lands.
                    yield _sse("token", {
                        "section_id": spec.section_id,
                        "text": piece,
                    })
                    continue

                drain.cancel()
                break

            section = await task

            restored = _restore_section(section, registry)
            sections.append(restored)

            if restored.status == "ok" and restored.body:
                written.append((restored.title, section.body))

            yield _sse("section", _section_payload(restored))

        total_ms = round((time.perf_counter() - started) * 1000)

        log_timing(
            "proposal",
            total_ms=total_ms,
            stage="generate",
            sections=len(sections),
            failed=sum(1 for item in sections if item.status != "ok"),
            untraceable=sum(len(item.untraceable) for item in sections),
            status="ok",
        )

        yield _sse("done", {
            "sections": [_section_payload(item) for item in sections],
            "latency_ms": {"total": total_ms},
        })

    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Proposal generation failed trace=%s", trace_id)
        log_timing(
            "proposal",
            stage="generate",
            total_ms=round((time.perf_counter() - started) * 1000),
            status="error",
            error=type(exc).__name__,
        )
        yield _sse("error", {
            "message": "Unable to write the proposal.",
            "code": "generation_failed",
        })


def _section_payload(section: Any) -> dict[str, Any]:
    return {
        "section_id": section.section_id,
        "number": section.number,
        "title": section.title,
        "shape": section.shape,
        "body": section.body,
        # Figures in the prose that appear nowhere in the ledger. Reported
        # rather than removed: the consultant decides whether the model
        # rounded a number or invented one.
        "untraceable": section.untraceable,
        "shape_mismatch": section.shape_mismatch,
        "status": section.status,
        "error": section.error,
    }


def _restore_section(section: Any, registry: EntityRegistry) -> Any:
    """Real names back into a written section.

    The same rule as everywhere: substitution happens on the way to a model,
    restoration on the way back, inside one request. A section is restored as
    soon as it is finished rather than at the end, so a generation that fails
    on section nine still hands back eight readable ones.
    """
    from dataclasses import replace as _replace

    return _replace(
        section,
        body=registry.restore(section.body),
        untraceable=[registry.restore(item) for item in section.untraceable],
    )


# Every section the catalogue knows. What a client is allowed to name.
SECTION_IDS = frozenset(SECTION_SPECS)


# The one format v1 ships. Behind ProposalExporter, so a second is a second
# class rather than a branch in the endpoint below.
proposal_exporter = DocxExporter()


@app.post("/api/proposal/export", response_model=None)
async def proposal_export(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> Response:
    """Hand back the proposal as a file.

    The export gate is enforced here and nowhere else that matters. The browser
    hides the button when it knows the gate is shut, which is a courtesy; this
    is the check, because a request can arrive without the browser.

    No model, no network, no sanitization. The state and the sections arrive
    with real names in them and are supposed to: the file goes to the
    consultant and then to their client. This is the one stage where the
    confidential values belong in the output.
    """
    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    blocked = blocked_reason(state)
    if blocked is not None:
        # 409 rather than 403: nothing is forbidden, something is unfinished,
        # and the message says which values and what to do about them.
        return JSONResponse(
            {"error": blocked, "code": "not_confirmed"}, status_code=409
        )

    sections = sections_from_dict(payload.get("sections"))
    if not sections:
        return JSONResponse(
            {
                "error": "There is nothing written to export yet.",
                "code": "nothing_written",
            },
            status_code=409,
        )

    # Internal copy: every value with its origin, and the untraceable figures
    # marked. Asked for explicitly, because it is the one version that must
    # never be mistaken for the client-facing draft.
    annotated = payload.get("annotated") is True

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")

    try:
        # Rendering is CPU work on a synchronous library. Off the event loop,
        # the same as document parsing, so a large proposal does not stall
        # every other request on the machine.
        content = await asyncio.to_thread(
            proposal_exporter.render, state, sections, annotated=annotated
        )
    except Exception as exc:
        logger.exception("Proposal export failed trace=%s", trace_id)
        log_timing(
            "proposal",
            stage="export",
            status="error",
            error=type(exc).__name__,
        )
        return JSONResponse(
            {"error": "Unable to build the file.", "code": "export_failed"},
            status_code=500,
        )

    filename = filename_for(state, proposal_exporter.extension)

    return Response(
        content=content,
        media_type=proposal_exporter.media_type,
        headers={
            # The filename is derived from the client name, so it is quoted
            # and it is the only place a confidential value reaches a header.
            # That is the point of the download.
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(content)),
        },
    )


@app.post("/api/proposal/edit", response_model=None)
async def proposal_edit(
    request: Request,
    caller: Authenticated | None = Depends(auth_deps.enforced_user),
) -> JSONResponse:
    """Read one editing instruction and say what it would do.

    Deliberately does not do it. A ledger edit invalidates every section that
    reads the changed value, and on this hardware rewriting three sections is
    minutes of somebody's time. So this returns the interpretation and the
    blast radius, the person agrees, and the browser asks /generate to rewrite
    exactly the sections named here.

    A ledger edit comes back with the new state already applied, because the
    replacement rule belongs on the server: one slot holds one value, and a
    client that appended instead would hand the generator two answers to the
    same question.
    """
    if edit_interpreter is None:
        return JSONResponse(
            {"error": "Service is not ready.", "code": "service_unavailable"},
            status_code=503,
        )

    payload = await request.json()

    if not isinstance(payload, dict):
        return JSONResponse({"error": "Expected an object."}, status_code=400)

    try:
        state = state_from_dict(payload.get("state"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    instruction = payload.get("instruction")
    instruction = instruction.strip() if isinstance(instruction, str) else ""

    if not instruction:
        # Answered without a model call, and without sanitizing nothing.
        return JSONResponse({
            "kind": "unclear",
            "reason": "Say what you would like changed.",
            "state": state_to_dict(state),
        })

    raw_written = payload.get("written")
    written = {
        item
        for item in (raw_written if isinstance(raw_written, list) else [])
        if isinstance(item, str) and item in SECTION_IDS
    }

    trace_id = uuid.uuid4().hex[:12]
    set_trace(trace_id, "proposal")

    try:
        # The instruction is a person's own words about their client, so it
        # gets the same treatment the ledger does: out in placeholders, back
        # once, inside this request.
        safe_state, registry, [safe_instruction] = await _sanitize_state(
            state, extra=[instruction]
        )
        edit = await edit_interpreter.interpret(
            safe_state, safe_instruction, written
        )
    except Exception as exc:
        logger.exception("Proposal edit failed trace=%s", trace_id)
        log_timing(
            "proposal",
            stage="edit",
            status="error",
            error=type(exc).__name__,
        )
        return JSONResponse(
            {
                "error": "Unable to read that instruction.",
                "code": "edit_failed",
                # The proposal is untouched, so the browser keeps what it has.
                "state": state_to_dict(state),
            },
            status_code=502,
        )

    if isinstance(edit, UnclearEdit):
        return JSONResponse({
            "kind": "unclear",
            "reason": registry.restore(edit.reason),
            "state": state_to_dict(state),
        })

    if isinstance(edit, ProseEdit):
        return JSONResponse({
            "kind": "prose",
            "section_id": edit.section_id,
            "note": registry.restore(edit.note),
            # One section, and it is the only one that changes.
            "stale": [edit.section_id],
            "state": state_to_dict(state),
        })

    assert isinstance(edit, LedgerEdit)

    restored = replace(
        edit,
        value=registry.restore(edit.value),
        invented=tuple(registry.restore(item) for item in edit.invented),
    )
    updated = apply_ledger_edit(state, restored)

    return JSONResponse({
        "kind": "fact",
        "slot_id": restored.slot_id,
        "value": restored.value,
        "origin": restored.origin,
        # Figures the model introduced that the instruction did not contain.
        # Why the value needs confirming, said rather than merely enforced.
        "invented": list(restored.invented),
        "needs_confirmation": restored.needs_confirmation,
        "stale": list(restored.stale),
        "state": state_to_dict(updated),
        "progress": _proposal_progress(updated),
    })


@app.post("/api/integrations/slack/ask", response_model=None)
async def slack_ask(
    request: Request, _identity: str = Depends(require_slack_service),
) -> StreamingResponse | JSONResponse:
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        body = None
    if (not isinstance(body, dict) or set(body) - {"question", "stream"}
            or body.get("stream", False) is not False):
        return JSONResponse({"error": {"code": "invalid_request",
            "message": "Slack accepts only question and stream=false."}}, status_code=400)
    # The same answer path as the browser, with no browser identity, no
    # history, and the client-work commands refused. The dependency above is
    # mandatory even when browser auth is disabled. A fresh body, not the
    # parsed one edited in place: nothing here should depend on the request
    # caching what it parsed.
    #
    # `response_profile` is set here rather than taken from the request: the
    # profile is a property of where the answer is going, and this route is the
    # only door into Slack. Without it the Slack presentation rules in
    # `generation/prompt_builder.py` were never reached by anything.
    return await _answer(
        request,
        {"question": body.get("question"), "stream": False, "response_profile": "slack"},
        caller=None, service="slack",
    )


@app.get("/api/integrations/slack/status")
def slack_status(_identity: str = Depends(require_slack_service)) -> dict:
    current = health()
    return {key: current[key] for key in (
        "status", "generation", "retriever_loaded", "graph_ready",
    )}


# Mount after all API routes, including authentication and proposal endpoints.
frontend_mounted = mount_frontend(app)
