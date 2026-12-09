import json
import time
from collections.abc import Iterator

from claude.model import ClaudeRequest, ClaudeResponse
from claude.process_manager import ClaudeProcessManager
from config import CLAUDE_RETRY_COUNT, CLAUDE_TIMEOUT_SECONDS


class ClaudeCLIClient:
    def __init__(self, process_manager: ClaudeProcessManager):
        self._process_manager = process_manager

    async def run(self, request: ClaudeRequest) -> ClaudeResponse:
        start_time = time.perf_counter()

        for attempt in range(CLAUDE_RETRY_COUNT + 1):
            try:
                stdout, stderr, return_code = await self._process_manager.run(
                prompt=request.prompt,
                timeout_seconds=(request.timeout_seconds or CLAUDE_TIMEOUT_SECONDS),
                # Every ClaudeRequest already names what it is for. Handing
                # that to the process manager is what lets one line of log say
                # which stage of a review was queued and for how long.
                purpose=request.task_type,
                )
                duration = time.perf_counter() - start_time

                if return_code != 0:
                    return ClaudeResponse(
                        text = stdout.strip(),
                        duration_seconds = duration,
                        success = False,
                        error = (
                            stderr.strip() or f"Claude exited with code {return_code}"
                        )
                    )

                return ClaudeResponse(
                    text = stdout.strip(),
                    duration_seconds = duration,
                    success = True
                )
            except TimeoutError as exc:
                if attempt < CLAUDE_RETRY_COUNT:
                    continue
                duration = time.perf_counter() - start_time

                return ClaudeResponse(
                        text="",
                        duration_seconds=duration,
                        success=False,
                        error=str(exc)
                    )

            except Exception as exc:
                duration = time.perf_counter() - start_time

                return ClaudeResponse(
                    text="",
                    duration_seconds=duration,
                    success=False,
                    error=str(exc)
                )

        raise RuntimeError("Claude retry loop exited unexpectedly.")

    def stream(self, request: ClaudeRequest) -> Iterator[str]:
        emitted_text = False
        final_text = ""

        for line in self._process_manager.stream(
            prompt=request.prompt,
            timeout_seconds=(request.timeout_seconds or CLAUDE_TIMEOUT_SECONDS),
            purpose=request.task_type,
        ):
            if not line.strip():
                continue

            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError("Claude returned invalid streaming output.") from exc

            if not isinstance(message, dict):
                raise TypeError("Claude returned invalid streaming output.")

            if message.get("type") == "stream_event":
                event = message.get("event", {})
                if not isinstance(event, dict):
                    continue

                delta = event.get("delta", {})
                if not isinstance(delta, dict):
                    continue

                if (
                    event.get("type") == "content_block_delta"
                    and delta.get("type") == "text_delta"
                ):
                    text = delta.get("text", "")
                    if text:
                        emitted_text = True
                        yield text

            elif message.get("type") == "result":
                if message.get("is_error"):
                    raise RuntimeError(
                        message.get("result") or "Claude streaming failed."
                    )

                result = message.get("result")
                if isinstance(result, str):
                    final_text = result

        if not emitted_text and final_text:
            yield final_text

