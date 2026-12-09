"""Every expensive operation outside the review graph reports itself.

The review path is covered by test_timing.py and test_review_pipeline.py. This
file covers the rest of the system: the local model, the embedder, hybrid
retrieval, external search, document parsing and review intake. Each one is
exercised with its outbound call faked, and each is checked for two things:
that the line appears with a usable duration, and that nothing confidential
reached it.

The second half matters more than it looks. Almost every operation here is
handed either a consultant's question or a client document, and the natural
thing to log is the argument. These tests exist so the natural thing keeps not
happening.

Nothing here reaches Ollama, Postgres, Tavily or the network.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from timing_capture import capture_timing

SECRET = "Northwind Traders"


def written(captured) -> str:
    """Everything the captured lines contain, as one searchable string."""
    return json.dumps(captured.records)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class LocalModelCalls(unittest.TestCase):
    """`llm_call`. Generation on this machine is the dominant cost."""

    def _server(self):
        from LLM.ollama_server import OllamaServer

        return OllamaServer(model="qwen3:8b", base_url="http://localhost:11434")

    def _request(self, text=SECRET):
        from LLM.model import GenerationRequest, Message

        return GenerationRequest([Message(role="user", content=text)])

    def test_generate_reports_duration_and_token_counts(self):
        payload = {
            "message": {"content": "an answer"},
            "model": "qwen3:8b",
            "prompt_eval_count": 1200,
            "eval_count": 340,
            "done_reason": "stop",
        }

        with capture_timing() as captured:
            with patch(
                "LLM.ollama_server.httpx.post",
                return_value=FakeResponse(payload),
            ):
                self._server().generate(self._request())

        line = captured.of("llm_call")[0]
        self.assertEqual("ollama", line["backend"])
        self.assertEqual("qwen3:8b", line["model"])
        self.assertEqual("generate", line["mode"])
        # A duration alone cannot say whether the model is on the CPU. A
        # duration with a token count can.
        self.assertEqual(1200, line["input_tokens"])
        self.assertEqual(340, line["output_tokens"])
        self.assertEqual(len(SECRET), line["prompt_chars"])
        self.assertEqual("ok", line["status"])

    def test_generate_reports_a_failure_without_the_prompt(self):
        import httpx

        with capture_timing() as captured:
            with patch(
                "LLM.ollama_server.httpx.post",
                side_effect=httpx.ReadTimeout("timed out"),
            ):
                with self.assertRaises(RuntimeError):
                    self._server().generate(self._request())

        line = captured.of("llm_call")[0]
        self.assertEqual("error", line["status"])
        self.assertEqual("ReadTimeout", line["error"])
        self.assertNotIn(SECRET, written(captured))

    def test_streaming_reports_time_to_first_token(self):
        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self):
                yield json.dumps({"message": {"content": "Hel"}})
                yield json.dumps({"message": {"content": "lo"}})

        with capture_timing() as captured:
            with patch(
                "LLM.ollama_server.httpx.stream", return_value=FakeStream()
            ):
                pieces = list(self._server().stream(self._request()))

        self.assertEqual(["Hel", "lo"], pieces)

        line = captured.of("llm_call")[0]
        self.assertEqual("stream", line["mode"])
        # A long total with a short ttft is a long answer. A long total with no
        # ttft at all is a model that never started.
        self.assertIn("ttft_ms", line)
        self.assertEqual(5, line["chars"])
        self.assertEqual("ok", line["status"])

    def test_an_abandoned_stream_is_reported_as_cancelled(self):
        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self):
                while True:
                    yield json.dumps({"message": {"content": "x"}})

        with capture_timing() as captured:
            with patch(
                "LLM.ollama_server.httpx.stream", return_value=FakeStream()
            ):
                stream = self._server().stream(self._request())
                next(stream)
                # What a browser disconnect looks like from in here.
                stream.close()

        self.assertEqual("cancelled", captured.of("llm_call")[0]["status"])


class EmbeddingCalls(unittest.TestCase):
    """`embedding`. One per query, and one per chunk during ingestion."""

    def test_an_embedding_reports_its_size_but_not_its_text(self):
        from embed.qwen_embedder import QwenOllamaEmbedder

        embedder = QwenOllamaEmbedder(
            model="qwen3-embedding:4b", storage_dimension=4
        )

        with capture_timing() as captured:
            with patch(
                "embed.qwen_embedder.httpx.post",
                return_value=FakeResponse({"embedding": [0.1, 0.2]}),
            ):
                embedder.embed_text(SECRET)

        line = captured.of("embedding")[0]
        self.assertEqual("qwen3-embedding:4b", line["model"])
        self.assertEqual(len(SECRET), line["chars"])
        self.assertEqual("ok", line["status"])
        self.assertNotIn(SECRET, written(captured))


class RetrievalIsBrokenIntoItsParts(unittest.TestCase):
    """`retrieval`. Four stages, three of them on different machines.

    An embedding call to Ollama, a Claude subprocess, and two Postgres queries.
    One duration over all four cannot say which was slow, and they have nothing
    in common to fix.
    """

    def _retriever(self):
        from retrieve.hybrid_retriever import HybridRetriever

        # __init__ opens a Postgres connection, which is not what is under
        # test. The object is built without running it.
        retriever = HybridRetriever.__new__(HybridRetriever)
        retriever.candidate_pool = 30
        retriever.dense_weight = 0.8
        retriever.sparse_weight = 0.2
        retriever.rrf_k = 60
        retriever.embedding_model = "qwen3-embedding:4b"
        # The branch's knobs, at the values the product runs with.
        retriever.expand_queries = True
        retriever.max_per_document = 2
        retriever.min_semantic_score = 0.0
        # No shared client, so expansion starts the CLI itself: the path these
        # tests time. The API's path is covered in test_model_fallback.py.
        retriever.expander = None
        return retriever

    @staticmethod
    def _row(chunk_id):
        return {
            "collection": "timing_test",
            "chunk_id": chunk_id,
            "content": "text",
            "source_path": "https://example.test/page",
            "source_name": "page",
            "semantic_score": 0.5,
            "keyword_score": 0.5,
        }

    def test_each_stage_is_reported_separately(self):
        retriever = self._retriever()

        with capture_timing() as captured:
            with (
                patch.object(retriever, "_embed_query", return_value="[0.1]"),
                patch.object(
                    retriever, "_expand_query", return_value=f"{SECRET} keywords"
                ),
                patch.object(
                    retriever,
                    "_semantic_search",
                    return_value=[self._row("a"), self._row("b")],
                ),
                patch.object(
                    retriever, "_keyword_search", return_value=[self._row("b")]
                ),
            ):
                results = retriever.retrieve(SECRET, top_k=1)

        self.assertEqual(1, len(results))

        line = captured.of("retrieval")[0]
        for field in (
            "embed_ms",
            "expand_ms",
            "semantic_ms",
            "keyword_ms",
            "fuse_ms",
        ):
            self.assertIn(field, line)

        self.assertEqual(2, line["semantic_hits"])
        self.assertEqual(1, line["keyword_hits"])
        self.assertEqual(1, line["returned"])
        self.assertTrue(line["expanded"])
        # The query is a consultant's question on the answer path.
        self.assertEqual(len(SECRET), line["query_chars"])
        self.assertNotIn(SECRET, written(captured))

    def test_query_expansion_is_reported_as_an_unqueued_claude_call(self):
        """It spawns Claude directly rather than through the process manager.

        That is a real bypass of CLAUDE_MAX_CONCURRENCY, and `queued: false` is
        how the log says so rather than leaving it invisible.
        """
        import subprocess

        retriever = self._retriever()
        retriever.timeout = 5.0

        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="keywords here", stderr=""
        )

        with capture_timing() as captured:
            with patch(
                "retrieve.hybrid_retriever.subprocess.run",
                return_value=completed,
            ):
                expanded = retriever._expand_query("how do workflows work")

        self.assertIn("keywords here", expanded)

        line = captured.of("claude_call")[0]
        self.assertEqual("query_expansion", line["purpose"])
        self.assertFalse(line["queued"])
        self.assertEqual(0, line["queue_wait_ms"])
        self.assertEqual("ok", line["status"])

    def test_a_timed_out_expansion_is_visible_rather_than_swallowed(self):
        """The failure this makes findable.

        Expansion returns the plain query on any error, so a 120-second timeout
        used to be indistinguishable from slow retrieval.
        """
        import subprocess

        retriever = self._retriever()
        retriever.timeout = 5.0

        with capture_timing() as captured:
            with patch(
                "retrieve.hybrid_retriever.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=5),
            ):
                self.assertEqual("q", retriever._expand_query("q"))

        self.assertEqual("timeout", captured.of("claude_call")[0]["status"])


class ExternalSearchCalls(unittest.TestCase):
    """`external_search`. The only stage that depends on another machine."""

    def _search(self, client):
        from tools.external_search import ExternalSearch

        return ExternalSearch(client=client, max_results=2)

    def test_a_search_reports_its_result_count_but_not_its_query(self):
        class FakeTavily:
            def search(self, query, max_results):
                return {
                    "results": [
                        {"content": "a", "title": "A", "url": "https://a.test"},
                        {"content": "b", "title": "B", "url": "https://b.test"},
                    ]
                }

        with capture_timing() as captured:
            self._search(FakeTavily()).search(SECRET)

        line = captured.of("external_search")[0]
        self.assertEqual(2, line["results"])
        self.assertEqual(len(SECRET), line["query_chars"])
        self.assertEqual("ok", line["status"])
        self.assertNotIn(SECRET, written(captured))

    def test_a_failed_search_is_reported_and_re_raised(self):
        class FailingTavily:
            def search(self, query, max_results):
                raise ConnectionError("no route to host")

        with capture_timing() as captured:
            with self.assertRaises(ConnectionError):
                self._search(FailingTavily()).search("public query")

        line = captured.of("external_search")[0]
        self.assertEqual("error", line["status"])
        self.assertEqual("ConnectionError", line["error"])


class ParsingAndIntake(unittest.TestCase):
    """`parse_document` and `intake`. Both run before any model is involved."""

    def test_parsing_reports_the_type_and_the_sizes_but_not_the_filename(self):
        from documents.parser import DocumentParser

        with capture_timing() as captured:
            DocumentParser().parse(
                f"{SECRET} proposal.txt", b"line one\n\nline two"
            )

        line = captured.of("parse_document")[0]
        self.assertEqual("txt", line["file_type"])
        self.assertEqual(18, line["bytes"])
        self.assertEqual(2, line["segments"])
        self.assertEqual("ok", line["status"])
        # Parsing happens before the entity registry exists, so a filename
        # naming the client cannot be pseudonymised yet. It is therefore never
        # written at all.
        self.assertNotIn(SECRET, written(captured))

    def test_an_unreadable_file_still_reports_its_parse_attempt(self):
        from documents.parser import DocumentParser

        with capture_timing() as captured:
            with self.assertRaises(Exception):
                DocumentParser().parse("broken.pdf", b"not a pdf at all")

        line = captured.of("parse_document")[0]
        self.assertEqual("pdf", line["file_type"])
        self.assertEqual("error", line["status"])

    def test_intake_reports_what_arrived_against_what_parsed(self):
        from review.intake import collect_documents

        with capture_timing() as captured:
            documents, failures = collect_documents(
                [
                    (f"{SECRET}.txt", b"readable text"),
                    ("broken.pdf", b"not a pdf at all"),
                ]
            )

        self.assertEqual(1, len(documents))
        self.assertEqual(1, len(failures))

        line = captured.of("intake")[0]
        self.assertEqual(2, line["uploads"])
        self.assertEqual(1, line["documents"])
        self.assertEqual(1, line["failed"])
        self.assertEqual("ok", line["status"])
        self.assertNotIn(SECRET, written(captured))


if __name__ == "__main__":
    unittest.main()
