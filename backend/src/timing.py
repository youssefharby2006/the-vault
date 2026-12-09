"""Where the time went.

Every expensive operation in the backend writes one line, greppable by a single
token:

    VaultTiming {"trace_id":"9f2ac1","flow":"review","event":"claude_call",
                 "purpose":"document_analysis","queue_wait_ms":41210,
                 "execution_ms":18320,"total_ms":59530,"status":"ok"}

The deployment target is one Mac mini running generation, embedding, retrieval
and storage against a shared memory budget, so almost every question about this
system is a question about which of those was on the critical path. Before
this module the log recorded that a request was accepted and, minutes later,
that it had finished, and the answer was a guess.

Covered: both graphs stage by stage, every Claude process split into waiting
and working, every Ollama generation and embedding, retrieval broken into its
four parts, external search, document parsing, review intake and external
ingestion.

These logs answer "what was slow in this run" using the request's trace id.
The same records also feed Prometheus, which answers "what is slow in
general". That is what `add_observer` is for: every timed operation in the
backend already funnels through `log_timing`, so an exporter is one
registration here rather than a call at every site. This module still knows
nothing about Prometheus, and works unchanged when nothing is registered.

What is never written
---------------------
No prompt, no document text, no filename, no question, no client name, no
exception message. Operations are identified by things the backend minted
itself: `document_id` is a content hash, `segment_id` is a position, and sizes
are reported as counts of characters rather than as the characters. Failures
are identified by exception class, because a message is the one field an
exception carries that routinely quotes the document that produced it. FR-30
makes no exception for telemetry.

Correlation
-----------
`set_trace` binds a trace id and a flow to the current context. Context
propagates into async tasks, into LangGraph's worker thread for synchronous
nodes, and through `asyncio.to_thread`, which covers every path a request
takes. It does NOT propagate into a bare `threading.Thread`; work that runs in
one reports `flow` as given and `trace_id` as `-`, which is honest rather than
wrong. The ingestion thread pool is the one place that happens today.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping, MutableMapping
from contextlib import asynccontextmanager, contextmanager
from typing import Any

# The token every one of these lines starts with. One token, so that
# `docker compose logs backend | Select-String "VaultTiming"` is the whole
# recipe and there is nothing else to remember. Narrow to one part of the
# system with the "flow" and "event" fields rather than with a second token.
EVENT_PREFIX = "VaultTiming"

# "uvicorn.error", not __name__. Uvicorn owns the console handler on that
# logger and configure_logging attaches the rotating file handler to it, so it
# is the only logger whose INFO records reach both `docker compose logs` and
# vault.log. A module logger here would propagate to a root logger that has no
# handler below WARNING, and these lines would silently go nowhere.
logger = logging.getLogger("uvicorn.error")

UNKNOWN = "-"

_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vault_trace_id", default=UNKNOWN
)
_flow: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vault_flow", default=UNKNOWN
)


def set_trace(trace_id: str, flow: str) -> None:
    """Bind this request's identity to the current context.

    Called once per request, at the top of the streaming generator. `flow`
    names which entry point this is: "review", "ask", "upload" or "startup".
    It matters because the flows share one machine and one Claude semaphore, so
    a review whose `queue_wait_ms` is large is usually waiting behind a
    question, and the log has to be able to show that.
    """
    _trace_id.set(trace_id)
    _flow.set(flow)


def current_trace() -> tuple[str, str]:
    """The bound trace id and flow, or `-` for work outside a request."""
    return _trace_id.get(), _flow.get()


def elapsed_ms(started: float) -> int:
    """Milliseconds since a `time.perf_counter()` reading."""
    return round((time.perf_counter() - started) * 1000)


#: Extra sinks for finished timing records. See `add_observer`.
_observers: list[Callable[[str, Mapping[str, Any]], None]] = []


def add_observer(observer: Callable[[str, Mapping[str, Any]], None]) -> None:
    """Also hand every timing record to `observer`, which must not raise.

    The record is the same mapping that is written to the log, so an observer
    sees `total_ms` and `status` for any operation that reports them, and
    nothing a call site did not already consider safe to log (FR-30). Adding
    one here is how a new sink is introduced: no call site changes.

    Registration is idempotent, so a restarted runtime does not double-count.
    """
    if observer not in _observers:
        _observers.append(observer)


def remove_observer(observer: Callable[[str, Mapping[str, Any]], None]) -> None:
    """Undo `add_observer`. Unregistered observers are ignored."""
    if observer in _observers:
        _observers.remove(observer)


def log_timing(event: str, **fields: Any) -> None:
    """Write one timing line, and offer it to every registered observer.

    `fields` is written in the order given, so a call site controls how its own
    line reads. Values are JSON-encoded, which keeps a line parseable later
    without committing to a metrics format now.
    """
    trace_id, flow = current_trace()
    record: dict[str, Any] = {
        "trace_id": trace_id,
        "flow": flow,
        "event": event,
    }
    record.update(fields)

    logger.info(
        "%s %s", EVENT_PREFIX, json.dumps(record, ensure_ascii=False, default=str)
    )

    for observer in _observers:
        try:
            observer(event, record)
        except Exception:
            # Telemetry is never allowed to fail the operation it measures, and
            # a broken sink must not silently swallow the timing line either,
            # which is why this runs after the log call rather than before it.
            logger.exception("Timing observer failed for event %s", event)


def _classify(exc: BaseException) -> str:
    """How a failure is named in the log.

    Timeouts are called out separately because "it timed out" and "it raised"
    are different problems with different fixes, and telling them apart is half
    the reason this instrumentation exists.
    """
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    return "error"


def _finish(
    event: str,
    started: float,
    record: MutableMapping[str, Any],
    exc: BaseException | None,
) -> None:
    """Complete the record and write it.

    The record is filled in place rather than copied, so an enclosing block can
    read the inner one's `total_ms` afterwards and report it as its own share.
    That is how `document_analysis` states how much of itself was
    sanitization.
    """
    record["total_ms"] = elapsed_ms(started)

    if exc is None:
        record["status"] = "ok"
    else:
        record["status"] = _classify(exc)
        # The class, never the message. An exception raised while parsing a
        # document routinely quotes the document in its message.
        record["error"] = type(exc).__name__

    log_timing(event, **record)


@contextmanager
def timed(event: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Time a block and write one line when it leaves, however it leaves.

    Yields the field dict so the body can add what it only learns at the end::

        with timed("document_review", document_id=analysis.document_id) as line:
            review = await service.review_document(...)
            line["findings"] = len(review.findings)

    A raising block still produces its line, which is the case that matters:
    the run that timed out is the one someone is reading the log to explain.
    """
    record: dict[str, Any] = dict(fields)
    started = time.perf_counter()

    try:
        yield record
    except BaseException as exc:
        _finish(event, started, record, exc)
        raise

    _finish(event, started, record, None)


@asynccontextmanager
async def atimed(event: str, **fields: Any):
    """`timed`, for an `async with`. Same contract, same line."""
    record: dict[str, Any] = dict(fields)
    started = time.perf_counter()

    try:
        yield record
    except BaseException as exc:
        _finish(event, started, record, exc)
        raise

    _finish(event, started, record, None)
