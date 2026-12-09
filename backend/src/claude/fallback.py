"""Claude first, every time; Gemini when Claude cannot answer.

This wraps the one ClaudeClient the backend builds at startup, and every
service already receives that object: the planner, the evaluator, the web
review, the answer stream, the reviewer, the proposal builder, the ClickUp
writer (behind its sanitization gate, so Gemini sees the same placeholders
Claude would) and the question split. None of them knows a backup exists.

The rules, applied in this order:

  1. Every call tries Claude first. Nothing remembers an earlier failure, by
     decision: a usage limit fails in seconds, so asking again costs little,
     and Claude is back the moment its limit resets.
  2. An overload or a server error is retried on Claude once. Those are often
     gone a moment later.
  3. A usage limit is not retried. Asking again seconds later cannot succeed.
  4. A timeout is not retried here. The CLI client has already retried it
     once, and a third wait of CLAUDE_TIMEOUT_SECONDS is time nobody sits
     through.
  5. Anything else Claude fails at, a missing `claude` command or an expired
     login included, goes to the backup too: Claude produced nothing.
  6. A stream switches only before its first word. After that, switching
     would show half of one answer followed by all of another, so the failure
     is raised as it always was.
  7. A reply Claude produced that a parser cannot read is not a failure here.
     It arrives with success=True, and the calling service's own retry
     handles it, on Claude.

Without a backup configured this module is not in the path at all:
`with_backup` returns the CLI client unchanged.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator

from langgraph.config import get_stream_writer

from claude.interface import ClaudeClient
from claude.model import ClaudeRequest, ClaudeResponse
from config import (
    CLAUDE_COMMAND,
    GEMINI_API_KEY,
    GEMINI_MAX_CONCURRENCY,
    GEMINI_MODEL,
    GEMINI_REQUESTS_PER_MINUTE,
    GEMINI_TIMEOUT_SECONDS,
)
from gemini.client import GeminiClient, Pacer
from timing import log_timing

# Why Claude did not answer: names for the log, and the retry decision.
LIMIT = "limit"
OVERLOADED = "overloaded"
SERVER_ERROR = "server_error"
TIMEOUT = "timeout"
MISSING = "missing"
FAILED = "failed"

# Worth one more try on Claude before the backup.
TRANSIENT = frozenset({OVERLOADED, SERVER_ERROR})

# Matched against what the CLI said, stdout and stderr together, lowercased.
# From Claude Code's error reference (code.claude.com/docs/en/errors, read
# 2026-09-15). Limits are checked first, because a limit message can also
# carry a status code that would otherwise read as an overload.
_LIMIT_MARKERS = (
    "hit your",  # "You've hit your session / weekly / Opus limit"
    "usage limit",
    "limit reached",
    "request rejected (429)",
    "rate limit",
    "temporarily limiting requests",
    "credit balance is too low",
    "spend limit",
    "usage credits required",
)
_OVERLOAD_MARKERS = ("529", "overloaded")
_SERVER_MARKERS = (
    "api error: 5",
    "internal server error",
    "server error mid-response",
    "agent terminated early",
)
_TIMEOUT_MARKERS = ("exceeded", "timed out", "timeout")

BACKUP_STAGE_MESSAGE = "Claude is unavailable, so the backup model is answering."


def classify(message: str, *, command_found: bool = True) -> str:
    """Why a Claude call failed, from what the CLI said."""
    if not command_found:
        return MISSING
    text = message.lower()
    if any(marker in text for marker in _LIMIT_MARKERS):
        return LIMIT
    if any(marker in text for marker in _OVERLOAD_MARKERS):
        return OVERLOADED
    if any(marker in text for marker in _SERVER_MARKERS):
        return SERVER_ERROR
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return TIMEOUT
    return FAILED


class FallbackClient:
    """A ClaudeClient that hands a call Claude could not answer to a backup."""

    def __init__(
        self,
        primary: ClaudeClient,
        backup: GeminiClient,
        *,
        command: str = CLAUDE_COMMAND,
    ) -> None:
        self._primary = primary
        self._backup = backup
        self._command = command

    async def run(self, request: ClaudeRequest) -> ClaudeResponse:
        response = await self._primary.run(request)
        if response.success:
            return response

        reason = self._reason(_said(response))
        if reason in TRANSIENT:
            response = await self._primary.run(request)
            if response.success:
                return response
            reason = self._reason(_said(response))

        self._switching(request, reason)
        backup = await self._backup.run(request)
        if backup.success:
            return backup

        return ClaudeResponse(
            text="",
            duration_seconds=backup.duration_seconds,
            success=False,
            error=(
                f"Claude could not answer ({reason}) and neither could the "
                f"backup model. {backup.error or ''}"
            ).strip(),
        )

    def stream(self, request: ClaudeRequest) -> Iterator[str]:
        tried_again = False
        reason = FAILED

        while True:
            emitted = False
            try:
                for chunk in self._primary.stream(request):
                    emitted = True
                    yield chunk
                return
            except Exception as exc:
                if emitted:
                    raise
                reason = self._reason(str(exc))
                if reason in TRANSIENT and not tried_again:
                    tried_again = True
                    continue
            break

        self._switching(request, reason)
        yield from self._backup.stream(request)

    def _reason(self, message: str) -> str:
        return classify(message, command_found=shutil.which(self._command) is not None)

    def _switching(self, request: ClaudeRequest, reason: str) -> None:
        log_timing(
            "model_fallback",
            purpose=request.task_type,
            reason=reason,
            backup=self._backup.provider,
            model=self._backup.model,
        )
        _announce()


def _said(response: ClaudeResponse) -> str:
    """Everything the CLI said about a failure. The CLI client puts stderr in
    `error` and stdout in `text`, and a limit message can arrive on either."""
    return f"{response.error or ''}\n{response.text or ''}"


def _announce() -> None:
    """Tell the person, when a person is watching a stream.

    Only inside a graph run, where LangGraph provides a writer. A direct call
    or a test has nobody to tell, and the answer must not fail for want of an
    audience.
    """
    try:
        writer = get_stream_writer()
        writer({
            "event": "stage",
            "data": {"stage": "backup_model", "message": BACKUP_STAGE_MESSAGE},
        })
    except Exception:
        return


def build_backup() -> GeminiClient | None:
    """The configured backup, or None when GEMINI_API_KEY is empty.

    Build it once and share it: the pacer inside is what keeps the whole
    process under the free tier's per-minute limit.
    """
    if not GEMINI_API_KEY:
        return None
    return GeminiClient(
        api_key=GEMINI_API_KEY,
        model=GEMINI_MODEL,
        pacer=Pacer(GEMINI_REQUESTS_PER_MINUTE, GEMINI_MAX_CONCURRENCY),
        timeout_seconds=GEMINI_TIMEOUT_SECONDS,
    )


def with_backup(primary: ClaudeClient, backup: GeminiClient | None) -> ClaudeClient:
    """`primary` with `backup` behind it, or `primary` alone when there is none."""
    return primary if backup is None else FallbackClient(primary, backup)
