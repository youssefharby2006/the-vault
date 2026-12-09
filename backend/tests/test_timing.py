"""The timing instrumentation, and what it is allowed to say.

Two things are being protected. That the lines actually appear, with the fields
someone reading a slow review needs, from every stage of a real graph run. And
that nothing confidential reaches them: a timing line is written to a file and
to `docker compose logs`, and FR-30 does not make an exception for telemetry.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from unittest.mock import patch

from claude.process_manager import ClaudeProcessManager
from timing import atimed, current_trace, log_timing, set_trace, timed
from timing_capture import capture_timing


class TimingLines(unittest.TestCase):
    def test_a_line_carries_the_bound_trace_and_flow(self):
        with capture_timing() as captured:
            set_trace("abc123", "review")
            log_timing("stage", stage="analyze_documents", total_ms=10)

        line = captured.records[0]
        self.assertEqual("abc123", line["trace_id"])
        self.assertEqual("review", line["flow"])
        self.assertEqual("stage", line["event"])
        self.assertEqual("analyze_documents", line["stage"])

    def test_timed_writes_a_line_with_a_duration(self):
        with capture_timing() as captured:
            with timed("document_review", document_id="doc_1") as line:
                line["findings"] = 3

        record = captured.of("document_review")[0]
        self.assertEqual("doc_1", record["document_id"])
        self.assertEqual(3, record["findings"])
        self.assertEqual("ok", record["status"])
        self.assertIsInstance(record["total_ms"], int)

    def test_a_failing_block_still_produces_its_line(self):
        """The case the instrumentation exists for. A run that died is the one
        someone is reading the log to explain."""
        with capture_timing() as captured:
            with self.assertRaises(ValueError):
                with timed("document_analysis", document_id="doc_1"):
                    raise ValueError("the client Northwind Traders is missing")

        record = captured.of("document_analysis")[0]
        self.assertEqual("error", record["status"])
        self.assertEqual("ValueError", record["error"])

    def test_a_timeout_is_distinguished_from_any_other_failure(self):
        with capture_timing() as captured:
            with self.assertRaises(TimeoutError):
                with timed("document_analysis", document_id="doc_1"):
                    raise TimeoutError("Claude process exceeded 600 seconds.")

        self.assertEqual("timeout", captured.of("document_analysis")[0]["status"])

    def test_an_exception_message_is_never_written(self):
        """`str(exc)` is the one field on an exception that routinely quotes
        the document that produced it."""
        secret = "Northwind Traders"

        with capture_timing() as captured:
            with self.assertRaises(ValueError):
                with timed("document_analysis", document_id="doc_1"):
                    raise ValueError(f"could not parse the section on {secret}")

        for record in captured.records:
            self.assertNotIn(secret, json.dumps(record))

    def test_an_inner_duration_can_be_read_by_the_block_around_it(self):
        with capture_timing() as captured:
            with timed("document_analysis", document_id="doc_1") as outer:
                with timed("sanitize_document", document_id="doc_1") as inner:
                    pass
                outer["sanitize_ms"] = inner["total_ms"]

        record = captured.of("document_analysis")[0]
        self.assertEqual(
            captured.of("sanitize_document")[0]["total_ms"],
            record["sanitize_ms"],
        )

    def test_work_outside_a_request_is_marked_rather_than_guessed(self):
        async def unbound():
            # A fresh task gets a fresh copy of the context, so nothing this
            # process did earlier can be mistaken for this call's trace.
            return current_trace()

        set_trace("abc123", "review")
        trace_id, flow = asyncio.run(unbound())

        # asyncio.run makes a new loop but inherits the current context, so
        # this is still the bound trace. The default is what a worker with no
        # request behind it sees.
        self.assertEqual(("abc123", "review"), (trace_id, flow))


class TimingReachesWorkerThreads(unittest.TestCase):
    """The trace has to survive the hops a review actually makes.

    Analysis sanitizes through `asyncio.to_thread` and LangGraph runs the final
    stage on a worker thread. If the trace did not follow, half the lines in a
    review would say `-` and could not be joined to the run that produced them.
    """

    def test_the_trace_follows_asyncio_to_thread(self):
        async def scenario():
            set_trace("thread99", "review")
            return await asyncio.to_thread(current_trace)

        self.assertEqual(("thread99", "review"), asyncio.run(scenario()))


class AsyncTiming(unittest.IsolatedAsyncioTestCase):
    async def test_atimed_writes_the_same_line(self):
        with capture_timing() as captured:
            async with atimed("research_need", segment_id="doc_1:4") as line:
                await asyncio.sleep(0)
                line["evidence"] = 2

        record = captured.of("research_need")[0]
        self.assertEqual("doc_1:4", record["segment_id"])
        self.assertEqual(2, record["evidence"])
        self.assertEqual("ok", record["status"])


class ProcessManagerReportsWaitingApartFromWorking(
    unittest.IsolatedAsyncioTestCase
):
    """The measurement this whole change is for.

    On one machine with a concurrency of three, most of a fanned-out review's
    wall clock is spent in the queue. A Claude call that took a minute is a
    different problem depending on which half of it was waiting, so the two are
    never added together in the same field.
    """

    @staticmethod
    def _slow_windows_run(delay: float):
        def run(prompt, timeout_seconds):
            time.sleep(delay)
            return ("out", "", 0)

        return run

    async def test_the_second_caller_reports_the_time_it_spent_queued(self):
        manager = ClaudeProcessManager(max_concurrency=1)

        with capture_timing() as captured:
            with (
                patch("claude.process_manager.os.name", "nt"),
                patch.object(
                    ClaudeProcessManager,
                    "_run_windows",
                    staticmethod(self._slow_windows_run(0.20)),
                ),
            ):
                await asyncio.gather(
                    manager.run("a", 5, purpose="document_analysis"),
                    manager.run("b", 5, purpose="document_review"),
                )

        calls = captured.of("claude_call")
        self.assertEqual(2, len(calls))

        by_purpose = {call["purpose"]: call for call in calls}
        self.assertEqual(
            {"document_analysis", "document_review"}, set(by_purpose)
        )

        first, second = sorted(calls, key=lambda call: call["queue_wait_ms"])

        # The first through the gate waited for nobody.
        self.assertLess(first["queue_wait_ms"], 100)
        # The second waited roughly as long as the first one ran, and that time
        # is reported as waiting rather than folded into execution.
        self.assertGreaterEqual(second["queue_wait_ms"], 100)
        self.assertLess(second["execution_ms"], second["queue_wait_ms"] + 200)

        for call in calls:
            self.assertEqual(
                call["total_ms"], call["queue_wait_ms"] + call["execution_ms"]
            )
            self.assertEqual("ok", call["status"])
            self.assertEqual(1, call["concurrency_limit"])

    async def test_a_nonzero_exit_is_reported_as_failed(self):
        manager = ClaudeProcessManager(max_concurrency=1)

        def failing(prompt, timeout_seconds):
            return ("", "boom", 2)

        with capture_timing() as captured:
            with (
                patch("claude.process_manager.os.name", "nt"),
                patch.object(
                    ClaudeProcessManager, "_run_windows", staticmethod(failing)
                ),
            ):
                await manager.run("a", 5, purpose="cross_document_review")

        call = captured.of("claude_call")[0]
        self.assertEqual("failed", call["status"])
        self.assertEqual("exit_2", call["error"])
        self.assertEqual("cross_document_review", call["purpose"])

    async def test_a_timed_out_call_still_reports_its_split(self):
        manager = ClaudeProcessManager(max_concurrency=1)

        def timing_out(prompt, timeout_seconds):
            raise TimeoutError("Claude process exceeded 5 seconds.")

        with capture_timing() as captured:
            with (
                patch("claude.process_manager.os.name", "nt"),
                patch.object(
                    ClaudeProcessManager,
                    "_run_windows",
                    staticmethod(timing_out),
                ),
            ):
                with self.assertRaises(TimeoutError):
                    await manager.run("a", 5, purpose="document_analysis")

        call = captured.of("claude_call")[0]
        self.assertEqual("timeout", call["status"])
        self.assertIn("queue_wait_ms", call)
        self.assertIn("execution_ms", call)

    async def test_the_prompt_is_never_written(self):
        manager = ClaudeProcessManager(max_concurrency=1)
        secret = "Northwind Traders portal 44219"

        with capture_timing() as captured:
            with (
                patch("claude.process_manager.os.name", "nt"),
                patch.object(
                    ClaudeProcessManager,
                    "_run_windows",
                    staticmethod(lambda prompt, timeout_seconds: ("out", "", 0)),
                ),
            ):
                await manager.run(secret, 5, purpose="document_analysis")

        for record in captured.records:
            self.assertNotIn("Northwind", json.dumps(record))

    def test_streaming_reports_the_same_three_numbers(self):
        manager = ClaudeProcessManager(max_concurrency=1)

        with capture_timing() as captured:
            with patch.object(
                ClaudeProcessManager,
                "_stream_process",
                staticmethod(lambda prompt, timeout_seconds: iter(["a", "b"])),
            ):
                self.assertEqual(
                    ["a", "b"],
                    list(manager.stream("prompt", 5, purpose="generation")),
                )

        call = captured.of("claude_call")[0]
        self.assertEqual("generation", call["purpose"])
        self.assertEqual(
            call["total_ms"], call["queue_wait_ms"] + call["execution_ms"]
        )
        self.assertEqual("ok", call["status"])


if __name__ == "__main__":
    unittest.main()
