import asyncio
import json
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from claude.client import ClaudeCLIClient
from claude.generation import ClaudeGeneration
from claude.model import ClaudeResponse
from claude.process_manager import ClaudeProcessManager
from LLM.model import GenerationRequest, Message


class FakeClaudeClient:
    def __init__(self, response: ClaudeResponse):
        self.response = response
        self.requests = []

    async def run(self, request):
        self.requests.append(request)
        return self.response

    def stream(self, request):
        self.requests.append(request)
        if not self.response.success:
            raise RuntimeError(self.response.error or "Claude streaming failed.")
        yield self.response.text


class ClaudeGenerationTests(unittest.TestCase):
    def test_generate_implements_model_server_contract(self):
        client = FakeClaudeClient(ClaudeResponse(text="Claude answer"))
        generation = ClaudeGeneration(client)
        request = GenerationRequest([
            Message(role="system", content="Follow the evidence."),
            Message(role="user", content="Answer the question."),
        ])

        response = generation.generate(request)

        self.assertEqual(response.text, "Claude answer")
        self.assertEqual(response.model, "claude-code")
        self.assertEqual(client.requests[0].task_type, "generation")
        self.assertEqual(
            client.requests[0].prompt,
            "SYSTEM:\nFollow the evidence.\n\nUSER:\nAnswer the question.",
        )

    def test_stream_forwards_client_pieces(self):
        client = FakeClaudeClient(ClaudeResponse(text="Complete answer"))
        generation = ClaudeGeneration(client)
        request = GenerationRequest([Message(role="user", content="Question")])

        self.assertEqual(list(generation.stream(request)), ["Complete answer"])
        self.assertEqual(client.requests[0].task_type, "generation")
        self.assertEqual(client.requests[0].prompt, "USER:\nQuestion")

    def test_generate_raises_when_claude_fails(self):
        client = FakeClaudeClient(
            ClaudeResponse(text="", success=False, error="terminal failed")
        )
        generation = ClaudeGeneration(client)
        request = GenerationRequest([Message(role="user", content="Question")])

        with self.assertRaisesRegex(RuntimeError, "terminal failed"):
            generation.generate(request)

    @patch("claude.generation.subprocess.run")
    @patch("claude.generation.shutil.which", return_value="/usr/local/bin/claude")
    def test_health_checks_claude_authentication(self, _which, run):
        run.return_value = subprocess.CompletedProcess([], 0)
        generation = ClaudeGeneration(FakeClaudeClient(ClaudeResponse(text="")))

        self.assertTrue(generation.health())
        run.assert_called_once_with(
            ["/usr/local/bin/claude", "auth", "status"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )

    @patch("claude.generation.subprocess.run")
    @patch("claude.generation.shutil.which", return_value="/usr/local/bin/claude")
    def test_health_is_false_when_claude_is_logged_out(self, _which, run):
        run.return_value = subprocess.CompletedProcess([], 1)
        generation = ClaudeGeneration(FakeClaudeClient(ClaudeResponse(text="")))

        self.assertFalse(generation.health())

    @patch("claude.generation.shutil.which", return_value=None)
    def test_health_is_false_when_claude_is_missing(self, _which):
        generation = ClaudeGeneration(FakeClaudeClient(ClaudeResponse(text="")))

        self.assertFalse(generation.health())

    @patch("claude.generation.subprocess.run")
    @patch("claude.generation.shutil.which", return_value="/usr/local/bin/claude")
    def test_a_passed_login_check_is_not_repeated_for_a_minute(self, _which, run):
        run.return_value = subprocess.CompletedProcess([], 0)
        generation = ClaudeGeneration(FakeClaudeClient(ClaudeResponse(text="")))

        self.assertTrue(generation.health())
        self.assertTrue(generation.health())
        self.assertEqual(run.call_count, 1)

        with patch("claude.generation.time.monotonic", return_value=time.monotonic() + 61):
            self.assertTrue(generation.health())
        self.assertEqual(run.call_count, 2)

    @patch("claude.generation.subprocess.run")
    @patch("claude.generation.shutil.which", return_value="/usr/local/bin/claude")
    def test_a_failed_login_check_is_repeated_so_a_fresh_login_shows_at_once(self, _which, run):
        run.return_value = subprocess.CompletedProcess([], 1)
        generation = ClaudeGeneration(FakeClaudeClient(ClaudeResponse(text="")))

        self.assertFalse(generation.health())
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertTrue(generation.health())
        self.assertEqual(run.call_count, 2)


class ClaudeProcessManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_max_concurrency_limits_active_terminal_processes(self):
        manager = ClaudeProcessManager(max_concurrency=1)
        active = 0
        peak_active = 0
        lock = threading.Lock()

        def fake_process(prompt, timeout_seconds):
            nonlocal active, peak_active
            with lock:
                active += 1
                peak_active = max(peak_active, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return prompt, "", 0

        with (
            patch.object(manager, "_run_windows", side_effect=fake_process),
            patch("claude.process_manager.os.name", "nt"),
        ):
            await asyncio.gather(
                manager.run("one", 1),
                manager.run("two", 1),
                manager.run("three", 1),
            )

        self.assertEqual(peak_active, 1)

    async def test_cancelled_request_keeps_slot_until_terminal_exits(self):
        manager = ClaudeProcessManager(max_concurrency=1)
        active = 0
        peak_active = 0
        lock = threading.Lock()
        started = threading.Event()

        def fake_process(prompt, timeout_seconds):
            nonlocal active, peak_active
            with lock:
                active += 1
                peak_active = max(peak_active, active)
            started.set()
            time.sleep(0.05)
            with lock:
                active -= 1
            return prompt, "", 0

        with (
            patch.object(manager, "_run_windows", side_effect=fake_process),
            patch("claude.process_manager.os.name", "nt"),
        ):
            first = asyncio.create_task(manager.run("one", 1))
            await asyncio.to_thread(started.wait)
            first.cancel()
            second = asyncio.create_task(manager.run("two", 1))

            with self.assertRaises(asyncio.CancelledError):
                await first
            await second

        self.assertEqual(peak_active, 1)

    def test_rejects_invalid_max_concurrency(self):
        with self.assertRaisesRegex(ValueError, "at least 1"):
            ClaudeProcessManager(max_concurrency=0)

    def test_stream_uses_partial_stream_json_flags(self):
        manager = ClaudeProcessManager(max_concurrency=1)

        class FakeStdin:
            def __init__(self):
                self.value = ""

            def write(self, value):
                self.value += value

            def close(self):
                pass

        class FakeStderr:
            @staticmethod
            def readlines():
                return []

        class FakeProcess:
            def __init__(self):
                self.stdin = FakeStdin()
                self.stdout = iter(["first\n", "second\n"])
                self.stderr = FakeStderr()
                self.return_code = None
                self.killed = False

            def wait(self, timeout=None):
                self.return_code = 0
                return self.return_code

            def poll(self):
                return self.return_code

            def kill(self):
                self.killed = True
                self.return_code = -1

        process = FakeProcess()

        with patch(
            "claude.process_manager.subprocess.Popen",
            return_value=process,
        ) as popen:
            lines = list(manager.stream("prompt", 1))

        self.assertEqual(lines, ["first\n", "second\n"])
        self.assertEqual(process.stdin.value, "prompt")
        command = popen.call_args.args[0]
        self.assertIn("stream-json", command)
        self.assertIn("--include-partial-messages", command)
        self.assertIn("--verbose", command)
        self.assertFalse(process.killed)

    def test_closing_stream_kills_process_before_releasing_slot(self):
        manager = ClaudeProcessManager(max_concurrency=1)
        killed = threading.Event()

        class FakeStdin:
            @staticmethod
            def write(_value):
                pass

            @staticmethod
            def close():
                pass

        class BlockingStdout:
            def __iter__(self):
                yield "first\n"
                killed.wait(1)

        class FakeStderr:
            @staticmethod
            def readlines():
                killed.wait(1)
                return []

        class FakeProcess:
            stdin = FakeStdin()
            stdout = BlockingStdout()
            stderr = FakeStderr()
            return_code = None

            def wait(self, timeout=None):
                return self.return_code

            def poll(self):
                return self.return_code

            def kill(self):
                self.return_code = -1
                killed.set()

        process = FakeProcess()

        with patch(
            "claude.process_manager.subprocess.Popen",
            return_value=process,
        ):
            stream = manager.stream("prompt", 1)
            self.assertEqual(next(stream), "first\n")
            stream.close()

        self.assertTrue(killed.is_set())

    def test_streaming_calls_share_concurrency_limit(self):
        manager = ClaudeProcessManager(max_concurrency=1)
        active = 0
        peak_active = 0
        lock = threading.Lock()

        def fake_stream(prompt, timeout_seconds):
            nonlocal active, peak_active
            with lock:
                active += 1
                peak_active = max(peak_active, active)
            try:
                time.sleep(0.02)
                yield prompt
            finally:
                with lock:
                    active -= 1

        with patch.object(manager, "_stream_process", side_effect=fake_stream):
            threads = [
                threading.Thread(target=lambda: list(manager.stream("prompt", 1)))
                for _ in range(3)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(peak_active, 1)


class FakeStreamingProcessManager:
    def __init__(self, lines):
        self.lines = lines
        self.calls = []

    def stream(self, prompt, timeout_seconds, purpose="unspecified"):
        self.calls.append((prompt, timeout_seconds, purpose))
        yield from self.lines


class ClaudeCLIClientStreamingTests(unittest.TestCase):
    def test_stream_yields_only_text_deltas(self):
        manager = FakeStreamingProcessManager([
            json.dumps({
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "Hello"},
                },
            }),
            json.dumps({
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "hidden"},
                },
            }),
            json.dumps({
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": " world"},
                },
            }),
            json.dumps({
                "type": "result",
                "is_error": False,
                "result": "Hello world",
            }),
        ])
        client = ClaudeCLIClient(manager)

        pieces = list(client.stream(self._request()))

        self.assertEqual(pieces, ["Hello", " world"])
        # The purpose travels with the prompt, which is what lets the
        # process manager say what it was queueing for.
        self.assertEqual(manager.calls, [("prompt", 5, "generation")])

    def test_stream_falls_back_to_final_result_without_deltas(self):
        manager = FakeStreamingProcessManager([
            json.dumps({
                "type": "result",
                "is_error": False,
                "result": "Complete answer",
            })
        ])
        client = ClaudeCLIClient(manager)

        self.assertEqual(
            list(client.stream(self._request())),
            ["Complete answer"],
        )

    def test_stream_raises_result_error(self):
        manager = FakeStreamingProcessManager([
            json.dumps({
                "type": "result",
                "is_error": True,
                "result": "generation failed",
            })
        ])
        client = ClaudeCLIClient(manager)

        with self.assertRaisesRegex(RuntimeError, "generation failed"):
            list(client.stream(self._request()))

    @staticmethod
    def _request():
        from claude.model import ClaudeRequest

        return ClaudeRequest(
            prompt="prompt",
            task_type="generation",
            timeout_seconds=5,
        )


if __name__ == "__main__":
    unittest.main()
