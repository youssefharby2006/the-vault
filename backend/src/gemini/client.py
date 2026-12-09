"""The backup model: Gemini, through Google's REST API.

It speaks the same ClaudeClient protocol as the CLI client (`run` and `stream`
over a ClaudeRequest), so claude/fallback.py can hand it the very request
Claude could not answer. httpx rather than Google's SDK: the backend already
depends on httpx, and two endpoints do not justify a new package.

Three things this file is careful about:

  * **Pacing.** The free tier allows a handful of requests a minute per Google
    Cloud project, and one question makes four to eight calls, so every call
    reserves a start time from a shared Pacer before it is sent. Calls queue
    rather than fail.
  * **One polite retry.** When Google still refuses with 429 and says how long
    to wait, the call waits that long once, if it is short, and then gives up
    with a sentence a person can read.
  * **The key.** It travels in the x-goog-api-key header, never in the URL, so
    it cannot land in a proxy log or an exception message. Prompts are never
    logged either: the timing line carries the purpose, the wait and the
    outcome, as the Claude line does.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import httpx

from claude.model import ClaudeRequest, ClaudeResponse
from timing import elapsed_ms, log_timing

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"

PROVIDER = "gemini"

# The longest "retry after" Google is taken up on. Anything longer is a quota
# that will not come back within one question, and waiting for it would only
# hold the person's request open for nothing.
MAX_RETRY_WAIT_SECONDS = 30.0

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)s?\s*$")


class GeminiError(RuntimeError):
    """The backup model did not produce an answer.

    `status` is a short name for the log ("rate_limited", "blocked",
    "http_503", ...); the message is for a person.
    """

    def __init__(
        self, message: str, *, status: str, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class Pacer:
    """At most `per_minute` starts in any sixty seconds, and `concurrency` at once.

    Shared by every GeminiClient in the process, because Google counts requests
    per project: two pacers would each allow the full rate and together exceed
    it. Start times are reserved in order, so a queue of callers drains at the
    allowed rate instead of all waking at once.
    """

    WINDOW_SECONDS = 60.0

    def __init__(
        self,
        per_minute: int,
        concurrency: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_minute = max(1, per_minute)
        self._clock = clock
        self._starts: deque[float] = deque()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max(1, concurrency))

    def reserve(self) -> float:
        """Claim the next start time. Returns how many seconds to wait for it."""
        with self._lock:
            now = self._clock()
            while self._starts and now - self._starts[0] >= self.WINDOW_SECONDS:
                self._starts.popleft()
            if len(self._starts) < self._per_minute:
                start = now
            else:
                start = max(
                    now, self._starts[-self._per_minute] + self.WINDOW_SECONDS
                )
            self._starts.append(start)
            return start - now

    async def enter_async(self) -> None:
        delay = self.reserve()
        if delay > 0:
            await asyncio.sleep(delay)
        # Polled rather than awaited: the slots are a threading semaphore
        # shared with the streaming path, which runs in a worker thread.
        while not self._slots.acquire(blocking=False):
            await asyncio.sleep(0.05)

    def enter(self) -> None:
        delay = self.reserve()
        if delay > 0:
            time.sleep(delay)
        self._slots.acquire()

    def leave(self) -> None:
        self._slots.release()


class GeminiClient:
    """Gemini behind the ClaudeClient protocol."""

    provider = PROVIDER

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        pacer: Pacer,
        timeout_seconds: float = 300.0,
        transport: Any = None,
    ) -> None:
        if not api_key:
            raise ValueError("GeminiClient needs an API key.")
        self._api_key = api_key
        self.model = model
        self._pacer = pacer
        self._timeout = timeout_seconds
        # Tests pass an httpx.MockTransport, which serves both clients.
        self._transport = transport

    async def run(self, request: ClaudeRequest) -> ClaudeResponse:
        started = time.perf_counter()
        await self._pacer.enter_async()
        queue_wait_ms = elapsed_ms(started)
        executing = time.perf_counter()
        status = "ok"

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as http:
                for attempt in range(2):
                    response = await http.post(
                        self._url("generateContent"),
                        headers=self._headers(),
                        json=_body(request.prompt),
                    )
                    try:
                        text = _answer_text(_payload(response))
                    except GeminiError as exc:
                        if _worth_waiting(exc, attempt):
                            await asyncio.sleep(exc.retry_after or 0)
                            continue
                        raise
                    return ClaudeResponse(
                        text=text.strip(),
                        duration_seconds=time.perf_counter() - started,
                        success=True,
                    )
            raise GeminiError("The backup model did not answer.", status="no_answer")
        except GeminiError as exc:
            status = exc.status
            return self._failure(started, str(exc))
        except httpx.TimeoutException:
            status = "timeout"
            return self._failure(started, self._timeout_message())
        except httpx.HTTPError as exc:
            status = "unreachable"
            return self._failure(
                started,
                f"The backup model could not be reached ({type(exc).__name__}).",
            )
        finally:
            self._pacer.leave()
            self._report(request, queue_wait_ms, executing, status)

    def stream(self, request: ClaudeRequest) -> Iterator[str]:
        started = time.perf_counter()
        self._pacer.enter()
        queue_wait_ms = elapsed_ms(started)
        executing = time.perf_counter()
        status = "ok"

        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as http:
                for attempt in range(2):
                    with http.stream(
                        "POST",
                        self._url("streamGenerateContent"),
                        params={"alt": "sse"},
                        headers=self._headers(),
                        json=_body(request.prompt),
                    ) as response:
                        if response.status_code != 200:
                            response.read()
                            error = _error_of(response)
                            if _worth_waiting(error, attempt):
                                time.sleep(error.retry_after or 0)
                                continue
                            raise error

                        emitted = False
                        for text in _sse_texts(response.iter_lines()):
                            emitted = True
                            yield text
                        if not emitted:
                            raise GeminiError(
                                "The backup model returned no text.", status="empty"
                            )
                        return
        except GeminiError as exc:
            status = exc.status
            raise
        except httpx.TimeoutException as exc:
            status = "timeout"
            raise GeminiError(self._timeout_message(), status="timeout") from exc
        except httpx.HTTPError as exc:
            status = "unreachable"
            raise GeminiError(
                f"The backup model could not be reached ({type(exc).__name__}).",
                status="unreachable",
            ) from exc
        except GeneratorExit:
            # The reader went away mid-answer. Not a failure of the model.
            status = "cancelled"
            raise
        finally:
            self._pacer.leave()
            self._report(request, queue_wait_ms, executing, status)

    # ------------------------------------------------------------- helpers

    def _url(self, method: str) -> str:
        return f"{API_ROOT}/{self.model}:{method}"

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self._api_key}

    def _timeout_message(self) -> str:
        return f"The backup model did not answer within {self._timeout:g} seconds."

    @staticmethod
    def _failure(started: float, message: str) -> ClaudeResponse:
        return ClaudeResponse(
            text="",
            duration_seconds=time.perf_counter() - started,
            success=False,
            error=message,
        )

    def _report(
        self,
        request: ClaudeRequest,
        queue_wait_ms: int,
        executing: float,
        status: str,
    ) -> None:
        """One line per call, beside Claude's `claude_call` lines."""
        execution_ms = elapsed_ms(executing)
        log_timing(
            "model_call",
            provider=PROVIDER,
            model=self.model,
            purpose=request.task_type,
            queue_wait_ms=queue_wait_ms,
            execution_ms=execution_ms,
            total_ms=queue_wait_ms + execution_ms,
            status=status,
        )


# ------------------------------------------------------------- the wire


def _body(prompt: str) -> dict[str, Any]:
    return {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}


def _worth_waiting(error: GeminiError, attempt: int) -> bool:
    return (
        attempt == 0
        and error.retry_after is not None
        and error.retry_after <= MAX_RETRY_WAIT_SECONDS
    )


def _seconds(value: object) -> float | None:
    """ "7s", "7.5s" or "7" as seconds; anything else as None."""
    if not isinstance(value, str):
        return None
    match = _DURATION.match(value)
    return float(match.group(1)) if match else None


def _payload(response: httpx.Response) -> dict[str, Any]:
    if response.status_code != 200:
        raise _error_of(response)
    try:
        data = response.json()
    except ValueError:
        raise GeminiError(
            "The backup model returned something that is not JSON.",
            status="bad_response",
        ) from None
    if not isinstance(data, dict):
        raise GeminiError(
            "The backup model returned an unexpected reply.", status="bad_response"
        )
    return data


def _error_of(response: httpx.Response) -> GeminiError:
    """Google's error body as one readable sentence, a status and a wait."""
    code = response.status_code
    message = ""
    retry_after = _seconds(response.headers.get("retry-after"))

    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        message = str(error.get("message") or "")
        for detail in error.get("details") or []:
            if isinstance(detail, dict) and str(detail.get("@type", "")).endswith(
                "RetryInfo"
            ):
                retry_after = _seconds(detail.get("retryDelay")) or retry_after

    status = {
        429: "rate_limited",
        404: "no_such_model",
        400: "rejected",
        401: "rejected",
        403: "rejected",
    }.get(code, f"http_{code}")
    reason = {
        "rate_limited": "is at its request limit",
        "no_such_model": "does not recognise the configured model (GEMINI_MODEL)",
        "rejected": "refused the request",
    }.get(status, f"failed with HTTP {code}")
    detail = f": {message[:200]}" if message else "."
    return GeminiError(
        f"The backup model {reason}{detail}", status=status, retry_after=retry_after
    )


def _parts_text(candidate: object) -> str:
    """Text parts only. Thoughts and their signatures are the model's working,
    not its answer."""
    if not isinstance(candidate, dict):
        return ""
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    return "".join(
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and isinstance(part.get("text"), str)
        and not part.get("thought")
    )


def _refusal(data: dict[str, Any]) -> GeminiError | None:
    feedback = data.get("promptFeedback")
    block = feedback.get("blockReason") if isinstance(feedback, dict) else None
    if block:
        return GeminiError(
            f"The backup model refused the prompt ({block}).", status="blocked"
        )
    return None


def _answer_text(data: dict[str, Any]) -> str:
    """The answer in a generateContent reply, or GeminiError saying why not."""
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise _refusal(data) or GeminiError(
            "The backup model returned no answer.", status="empty"
        )

    text = _parts_text(candidates[0])
    if not text.strip():
        first = candidates[0]
        finish = first.get("finishReason") if isinstance(first, dict) else None
        raise GeminiError(
            f"The backup model returned no text ({finish or 'no reason given'}).",
            status="empty",
        )
    return text


def _sse_texts(lines: Iterable[str]) -> Iterator[str]:
    """The text in each `data:` line of a streamGenerateContent?alt=sse reply.

    The last chunk usually carries no text, only a finish reason and a thought
    signature, so an empty chunk is skipped rather than treated as the end.
    """
    for line in lines:
        if not line.startswith("data:"):
            continue
        try:
            chunk = json.loads(line[5:].strip())
        except ValueError:
            raise GeminiError(
                "The backup model's stream was not readable.", status="bad_response"
            ) from None
        if not isinstance(chunk, dict):
            continue

        candidates = chunk.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            refusal = _refusal(chunk)
            if refusal is not None:
                raise refusal
            continue

        text = _parts_text(candidates[0])
        if text:
            yield text
