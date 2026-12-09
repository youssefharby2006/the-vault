"""One place decides how many Claude terminals this machine will tolerate.

That makes it also the only place that can tell waiting apart from working. On
one Mac mini with a concurrency of three, a review that fans out over ten
documents spends most of its wall clock in the queue, and a Claude call that
took a minute is a completely different problem depending on whether it sat
for fifty seconds and ran for ten or the other way round. Every call therefore
reports both halves, plus the purpose it was queued for, so a slow request
can be read off the log instead of guessed at.
"""

import asyncio
import os
import queue
import subprocess
import threading
import time
from collections.abc import Iterator

from config import CLAUDE_COMMAND, CLAUDE_MAX_CONCURRENCY
from timing import elapsed_ms, log_timing

# What a call says it is for when nobody said. Every real call site passes
# ClaudeRequest.task_type, which is already distinct per purpose.
UNSPECIFIED_PURPOSE = "unspecified"


def _status_for(exc: BaseException) -> str:
    """Timeouts, cancellations and everything else are different diagnoses.

    A timeout means the call needs a longer budget or a smaller prompt; a
    cancellation means the browser went away and nothing is wrong here.
    Collapsing them into "error" would hide the distinction the log exists to
    make.
    """
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "cancelled"
    return "error"


class ClaudeProcessManager:
    def __init__(
        self,
        max_concurrency: int = CLAUDE_MAX_CONCURRENCY,
    ):
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1.")

        # Claude planning runs on the API event loop while final generation can
        # run in a LangGraph worker thread. A threading semaphore keeps one
        # shared limit across both execution contexts.
        self._semaphore = threading.BoundedSemaphore(max_concurrency)
        self._max_concurrency = max_concurrency

        # Only for the log. Incremented before the wait and decremented after
        # it, so the value read at acquisition is how many other calls were
        # contending, which is the number that explains a long queue_wait_ms.
        self._waiting = 0
        self._waiting_lock = threading.Lock()

    def _enter_queue(self) -> tuple[float, int]:
        with self._waiting_lock:
            self._waiting += 1
            contending = self._waiting
        return time.perf_counter(), contending

    def _leave_queue(self) -> None:
        with self._waiting_lock:
            self._waiting -= 1

    def _report(
        self,
        purpose: str,
        queue_wait_ms: int,
        started_execution: float,
        status: str,
        error: str | None = None,
    ) -> None:
        """One line per Claude call, whatever happened to it.

        The prompt is never touched here. It is the sanitized document, and it
        belongs in the process, not in the log.
        """
        execution_ms = elapsed_ms(started_execution)

        log_timing(
            "claude_call",
            # Beside the backup's `model_call` lines, which say gemini.
            provider="claude",
            purpose=purpose,
            queue_wait_ms=queue_wait_ms,
            execution_ms=execution_ms,
            total_ms=queue_wait_ms + execution_ms,
            concurrency_limit=self._max_concurrency,
            status=status,
            **({"error": error} if error else {}),
        )

    async def run(
        self,
        prompt: str,
        timeout_seconds: float,
        purpose: str = UNSPECIFIED_PURPOSE,
    ) -> tuple[str, str, int]:

        queue_started, contending = self._enter_queue()
        try:
            while not self._semaphore.acquire(blocking=False):
                await asyncio.sleep(0.01)
        finally:
            self._leave_queue()

        queue_wait_ms = elapsed_ms(queue_started)
        started_execution = time.perf_counter()
        status = "ok"
        error: str | None = None

        if contending > 1:
            # Said once, at the point the number is known, rather than folded
            # into the result line where it would read as the state at the end.
            log_timing(
                "claude_queue",
                purpose=purpose,
                waiting=contending,
                concurrency_limit=self._max_concurrency,
                queue_wait_ms=queue_wait_ms,
            )

        try:
            if os.name == "nt":
                process_task = asyncio.create_task(
                    asyncio.to_thread(
                        self._run_windows,
                        prompt,
                        timeout_seconds,
                    )
                )

                try:
                    result = await asyncio.shield(process_task)
                    return_code = result[2]
                    if return_code != 0:
                        status = "failed"
                        error = f"exit_{return_code}"
                    return result
                except asyncio.CancelledError:
                    # subprocess.run cannot be stopped through asyncio. Keep
                    # the slot until its worker exits so another Claude
                    # terminal cannot start above the configured limit.
                    await asyncio.gather(process_task, return_exceptions=True)
                    raise

            process = await asyncio.create_subprocess_exec(
                CLAUDE_COMMAND,
                "-p",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(input=prompt.encode()),
                    timeout=timeout_seconds,
                )

                return_code = await process.wait()

            except TimeoutError:
                process.kill()
                await process.wait()

                raise TimeoutError(
                    f"Claude process exceeded {timeout_seconds} seconds."
                )
            except asyncio.CancelledError:
                process.kill()
                await process.wait()
                raise

            if return_code != 0:
                status = "failed"
                error = f"exit_{return_code}"

            return (
                stdout.decode(),
                stderr.decode(),
                return_code,
            )
        except BaseException as exc:
            status = _status_for(exc)
            error = type(exc).__name__
            raise
        finally:
            # Released before the line is written, so the slot is never held
            # for the duration of a log call, and the line is written whether
            # the call returned, raised or was cancelled.
            self._semaphore.release()
            self._report(
                purpose, queue_wait_ms, started_execution, status, error
            )

    def stream(
        self,
        prompt: str,
        timeout_seconds: float,
        purpose: str = UNSPECIFIED_PURPOSE,
    ) -> Iterator[str]:
        # Blocking acquire rather than the polling loop above: this runs in a
        # worker thread, so there is no event loop here to starve.
        queue_started, contending = self._enter_queue()
        try:
            self._semaphore.acquire()
        finally:
            self._leave_queue()

        queue_wait_ms = elapsed_ms(queue_started)
        started_execution = time.perf_counter()
        status = "ok"
        error: str | None = None

        if contending > 1:
            log_timing(
                "claude_queue",
                purpose=purpose,
                waiting=contending,
                concurrency_limit=self._max_concurrency,
                queue_wait_ms=queue_wait_ms,
            )

        try:
            yield from self._stream_process(prompt, timeout_seconds)
        except BaseException as exc:
            status = _status_for(exc)
            error = type(exc).__name__
            raise
        finally:
            self._semaphore.release()
            # execution_ms here is time to the last token, not time to the
            # first. A stream that is producing text slowly and one that is
            # stuck look the same from outside, and this measures the whole
            # generation either way.
            self._report(
                purpose, queue_wait_ms, started_execution, status, error
            )

    @staticmethod
    def _stream_process(
        prompt: str,
        timeout_seconds: float,
    ) -> Iterator[str]:
        process = subprocess.Popen(
            [
                CLAUDE_COMMAND,
                "-p",
                "--output-format",
                "stream-json",
                "--include-partial-messages",
                "--verbose",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None

        stdout_lines: queue.Queue[str | None] = queue.Queue()
        stderr_parts: list[str] = []

        def read_stdout() -> None:
            try:
                for line in process.stdout:
                    stdout_lines.put(line)
            finally:
                stdout_lines.put(None)

        def read_stderr() -> None:
            stderr_parts.extend(process.stderr.readlines())

        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=read_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()

        deadline = time.monotonic() + timeout_seconds

        try:
            try:
                process.stdin.write(prompt)
                process.stdin.close()
            except BrokenPipeError:
                pass

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Claude process exceeded {timeout_seconds} seconds."
                    )

                try:
                    line = stdout_lines.get(timeout=min(0.1, remaining))
                except queue.Empty:
                    continue

                if line is None:
                    break

                yield line

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Claude process exceeded {timeout_seconds} seconds."
                )

            try:
                return_code = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError(
                    f"Claude process exceeded {timeout_seconds} seconds."
                ) from exc

            stderr_thread.join(timeout=1)

            if return_code != 0:
                error = "".join(stderr_parts).strip()
                raise RuntimeError(
                    error or f"Claude exited with code {return_code}"
                )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

            stdout_thread.join(timeout=1)
            stderr_thread.join(timeout=1)

    @staticmethod
    def _run_windows(
        prompt: str,
        timeout_seconds: float,
    ) -> tuple[str, str, int]:
        """Run Claude without relying on Uvicorn's Windows event loop.

        Windows selector loops do not implement asyncio subprocess transports.
        subprocess.run owns and times out the child synchronously while
        asyncio.to_thread keeps the FastAPI event loop responsive.
        """
        try:
            result = subprocess.run(
                [CLAUDE_COMMAND, "-p"],
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"Claude process exceeded {timeout_seconds} seconds."
            ) from exc

        return result.stdout, result.stderr, result.returncode
