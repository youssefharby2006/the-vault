import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

import api
from auth import service_token
from claude.model import ReviewedExternalEvidence
from orchestration.state import VaultState


class AskResponseModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.auth = patch.object(api.auth_config, "ENFORCE", False)
        self.auth.start()
        self.addCleanup(self.auth.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()

    def make_graph(self, *, fail=False, external=False):
        self.calls = 0
        self.ingested = False
        self.sources = [{"id": 1, "title": "Corpus", "source": "internal", "url": None}]

        def answer(state):
            self.calls += 1
            writer = get_stream_writer()
            writer({"event": "sources", "data": {"sources": self.sources}})
            writer({"event": "token", "data": {"text": "Hello "}})
            if fail:
                raise RuntimeError("private backend details")
            writer({"event": "token", "data": {"text": "world"}})
            result = {"final_answer": "Hello world", "sources": self.sources}
            if external:
                result["external_reviews"] = [ReviewedExternalEvidence(
                    title="External", url="https://example.test/page", relevant_evidence="Evidence",
                )]
            return result

        def ingestion(state):
            self.ingested = True
            return {"external_ingested_count": 1}

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", answer)
        builder.add_node("ingestion", ingestion)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", "ingestion")
        builder.add_edge("ingestion", END)
        return builder.compile()

    async def test_json_returns_complete_answer_sources_and_timings_once(self):
        with patch.object(api, "compiled_graph", self.make_graph()):
            response = await self.client.post(
                "/api/ask", json={"question": "Question", "stream": False},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/json")
        result = response.json()
        self.assertEqual(result["answer"], "Hello world")
        self.assertEqual(result["sources"], self.sources)
        self.assertIn("total", result["latency_ms"])
        self.assertNotIn("ingestion", result["latency_ms"])
        self.assertEqual(self.calls, 1)
        self.assertFalse(self.ingested)

    async def test_json_body_is_sent_while_background_ingestion_is_still_running(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_ingestion(reviews, trace_id):
            self.assertEqual(reviews[0].url, "https://example.test/page")
            started.set()
            await release.wait()

        with patch.object(api, "compiled_graph", self.make_graph(external=True)), patch.object(
            api, "_ingest_external", side_effect=slow_ingestion,
        ) as ingest:
            try:
                response = await asyncio.wait_for(self.client.post(
                    "/api/ask", json={"question": "Question", "stream": False},
                ), timeout=2)
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertEqual(response.json()["answer"], "Hello world")
                self.assertTrue(api._background)
                self.assertFalse(self.ingested)
                ingest.assert_awaited_once()
            finally:
                release.set()
                await asyncio.gather(*list(api._background))

    async def test_background_ingestion_failure_preserves_successful_answer(self):
        with patch.object(api, "compiled_graph", self.make_graph(external=True)), patch.object(
            api, "ingest_external_evidence", side_effect=RuntimeError("private details"),
        ), self.assertLogs("uvicorn.error", level="ERROR") as logs:
            response = await self.client.post(
                "/api/ask", json={"question": "Question", "stream": False},
            )
            await asyncio.gather(*list(api._background))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"], "Hello world")
        self.assertTrue(any("Background ingestion failed" in line for line in logs.output))
        self.assertNotIn("private details", response.text)

    async def test_default_and_explicit_streaming_preserve_sse(self):
        for options in ({}, {"stream": True}):
            with self.subTest(options=options):
                with patch.object(api, "compiled_graph", self.make_graph()):
                    response = await self.client.post(
                        "/api/ask", json={"question": "Question", **options},
                    )
                self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
                self.assertEqual(response.text.count("event: token\n"), 2)
                self.assertIn("event: done\n", response.text)
                self.assertEqual(self.calls, 1)
                self.assertFalse(self.ingested)

    async def test_json_failure_does_not_return_partial_answer_or_private_error(self):
        with patch.object(api, "compiled_graph", self.make_graph(fail=True)):
            response = await self.client.post(
                "/api/ask", json={"question": "Question", "stream": False},
            )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "graph_failed")
        self.assertNotIn("answer", response.json())
        self.assertNotIn("private backend details", response.text)

    async def test_json_readiness_and_input_errors(self):
        with patch.object(api, "compiled_graph", None):
            for question, status in (("Question", 503), ("", 400), (42, 400)):
                with self.subTest(question=question):
                    response = await self.client.post(
                        "/api/ask", json={"question": question, "stream": False},
                    )
                    self.assertEqual(response.status_code, status)
                    self.assertIn("error", response.json())

    async def test_stream_requires_boolean(self):
        for stream in ("false", 0, None):
            with self.subTest(stream=stream):
                response = await self.client.post(
                    "/api/ask", json={"question": "Question", "stream": stream},
                )
                self.assertEqual(response.status_code, 400)

    async def test_slack_is_refused_a_command_the_browser_answers(self):
        """The same graph, the same question: refused for Slack, answered in the browser."""
        with tempfile.TemporaryDirectory() as directory:
            token, digest = Path(directory) / "token", Path(directory) / "digest"
            service_token.issue(token, digest)
            with patch.dict(os.environ, {"VAULT_SLACK_TOKEN_HASH_FILE": str(digest)}), \
                    patch.object(api, "compiled_graph", self.make_graph()):
                refused = await self.client.post(
                    "/api/integrations/slack/ask",
                    headers={"Authorization": "Bearer " + token.read_text().strip()},
                    json={"question": "/clickup what is open?"},
                )
                self.assertEqual(refused.status_code, 400)
                self.assertEqual(refused.json()["error"]["message"], api.SERVICE_COMMANDS_REFUSED)
                self.assertEqual(self.calls, 0)

                answered = await self.client.post(
                    "/api/ask", json={"question": "/clickup what is open?", "stream": False},
                )
                self.assertEqual(answered.status_code, 200)
                self.assertEqual(answered.json()["answer"], "Hello world")
                self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()
