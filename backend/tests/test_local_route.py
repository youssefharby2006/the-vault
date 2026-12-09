"""The path that keeps ClickUp work on this machine: retrieve, then write."""

from __future__ import annotations

import asyncio

import pytest

from orchestration.commands import LOCAL_SOURCES
from orchestration.graph import build_graph, route_source
from orchestration.nodes.local_search import LocalSearchNode
from retrieve.hybrid_retriever import TABLES, _keyword_sql, _like_prefix, _semantic_sql
from retrieve.model import RetrievedChunk
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch


class FakeRetriever:
    def __init__(self, chunks=()):
        self.chunks = list(chunks)
        self.calls = []

    def retrieve(self, query, top_k=5, *, source_prefix=None):
        self.calls.append((query, top_k, source_prefix))
        return self.chunks

    def close(self):
        pass


def chunk(text, source="https://app.clickup.com/t/868j1zcc7?attachment=a"):
    return RetrievedChunk(id=text, text=text, source=source, score=1.0)


class TestRouting:
    def test_every_clickup_source_takes_the_local_path(self):
        assert route_source({"source": "comments"}) == "local"
        assert route_source({"source": "clickup"}) == "local"
        assert route_source({"source": "notion"}) == "local"
        assert route_source({"source": "attachments"}) == "attachments"
        assert route_source({"source": "documents"}) == "plan"
        assert route_source({}) == "plan"
        assert LOCAL_SOURCES == {"comments", "clickup", "notion", "docs", "attachments"}


class TestSearch:
    def test_a_task_narrows_retrieval_to_that_tasks_documents(self):
        clickup = FakeRetriever([chunk("the report says X")])
        search = VaultSearch(FakeRetriever(), clickup_retriever=clickup)
        out = asyncio.run(LocalSearchNode(search, top_k=3).run({
            "source": "clickup", "question": "what does the report say", "task_id": "868j1zcc7",
        }))
        assert clickup.calls == [("what does the report say", 3, "https://app.clickup.com/t/868j1zcc7")]
        [evidence] = out["evidence"]
        assert evidence.source == "internal" and evidence.text == "the report says X"
        assert evidence.url == "https://app.clickup.com/t/868j1zcc7?attachment=a"
        assert out["planned_queries"] == ["what does the report say"]

    def test_without_a_task_the_whole_table_is_read(self):
        clickup = FakeRetriever([chunk("a"), chunk("b")])
        search = VaultSearch(FakeRetriever(), clickup_retriever=clickup)
        out = asyncio.run(LocalSearchNode(search).run({"source": "clickup", "question": "q"}))
        assert clickup.calls[0][2] is None and len(out["evidence"]) == 2

    def test_a_missing_retriever_yields_nothing_rather_than_the_wrong_corpus(self):
        documents = FakeRetriever([chunk("public doc")])
        search = VaultSearch(documents)
        out = asyncio.run(LocalSearchNode(search).run({"source": "clickup", "question": "q"}))
        assert out["evidence"] == [] and documents.calls == []

    def test_the_request_model_carries_the_task(self):
        request = VaultSearchRequest("q", 5, "clickup", task_id="t1")
        assert request.task_id == "t1"

    def test_several_questions_are_retrieved_one_by_one_and_kept_apart(self):
        clickup = FakeRetriever([chunk("x")])
        search = VaultSearch(FakeRetriever(), clickup_retriever=clickup)
        out = asyncio.run(LocalSearchNode(search, top_k=2).run({
            "source": "clickup", "question": "ignored when queries are given",
            "queries": ["what was built", "what was delivered"], "task_id": "t1",
        }))
        assert [call[0] for call in clickup.calls] == ["what was built", "what was delivered"]
        assert all(call[2] == "https://app.clickup.com/t/t1" for call in clickup.calls)
        assert out["planned_queries"] == ["what was built", "what was delivered"]
        assert [len(group) for group in out["evidence_by_query"]] == [1, 1]
        assert len(out["evidence"]) == 2, "the union, for the log and the origin summary"


class TestRetrieverSql:
    def test_the_clickup_table_is_known_and_the_filter_is_by_source_prefix(self):
        assert TABLES["clickup"] == "internal_document_chunks"
        assert "WHERE" not in _semantic_sql("internal_document_chunks")
        assert "source_path = %(prefix)s OR source_path LIKE %(prefix_like)s" in _semantic_sql("internal_document_chunks", filtered=True)
        keyword = _keyword_sql("internal_document_chunks", filtered=True)
        assert keyword.count("WHERE") == 1 and "AND (source_path = %(prefix)s" in keyword

    def test_the_like_prefix_matches_the_task_and_its_attachments_only(self):
        assert _like_prefix("https://app.clickup.com/t/868j1zcc7") == "https://app.clickup.com/t/868j1zcc7?%"
        assert _like_prefix("https://x/a_b%c") == "https://x/a\\_b\\%c?%"


class NeverClaude:
    async def plan(self, *a, **k):
        raise AssertionError("the local path must not reach the planner")

    async def evaluate(self, *a, **k):
        raise AssertionError("the local path must not reach the evaluator")

    async def review_external_evidence(self, *a, **k):
        raise AssertionError("the local path must not reach the external review")


class NeverSearch:
    def search(self, query):
        raise AssertionError("the local path must not reach the web")


class LocalWriter:
    def __init__(self):
        self.seen = []
        self.markers = []

    def stream_answer(self, question, evidence, history=None, *, first_marker=1, markers=None, max_tokens=None, extra_rules=None):
        self.seen.append((question, [e.text for e in evidence]))
        self.markers.append(list(markers) if markers is not None else [first_marker])
        yield "local answer"


@pytest.mark.parametrize("key", ["comments", "clickup"])
def test_comments_and_clickup_run_end_to_end_without_any_external_call(key):
    retriever = FakeRetriever([chunk("said on the task")])
    search = VaultSearch(FakeRetriever(), comment_retriever=retriever if key == "comments" else None,
                         clickup_retriever=retriever if key == "clickup" else None)
    shared_writer = LocalWriter()
    local_writer = LocalWriter()
    graph = build_graph(
        claude_service=NeverClaude(), vault_search=search, external_search=NeverSearch(),
        generation_service=shared_writer, local_generation_service=local_writer,
    )
    out = asyncio.run(graph.ainvoke({"question": "what was said", "source": key, "evidence": []}))
    assert out["final_answer"] == "local answer"
    assert local_writer.seen == [("what was said", ["said on the task"])]
    assert shared_writer.seen == [], "the shared writer may be Claude; the local path never uses it"
    assert out["sources"][0]["source"] == "internal"


def test_several_questions_get_one_answer_each_on_one_source_list():
    """The same shape `/attachment` has: numbered answers, and the second
    answer's evidence numbered from where the first one's ended."""
    retriever = FakeRetriever([chunk("a"), chunk("b")])
    search = VaultSearch(FakeRetriever(), clickup_retriever=retriever)
    writer = LocalWriter()
    graph = build_graph(
        claude_service=NeverClaude(), vault_search=search, external_search=NeverSearch(),
        generation_service=LocalWriter(), local_generation_service=writer,
    )
    out = asyncio.run(graph.ainvoke({
        "question": "what was built / what was delivered", "source": "clickup", "evidence": [],
        "queries": ["what was built", "what was delivered"], "task_id": "t1",
    }))
    assert [q for q, _ in writer.seen] == ["what was built", "what was delivered"]
    # Both questions retrieved chunks of the same task document, so both cite
    # it as [1] and the source list holds it once.
    assert writer.markers == [[1, 1], [1, 1]]
    assert [s["id"] for s in out["sources"]] == [1]
    assert out["final_answer"] == (
        "**1. what was built**\n\nlocal answer\n\n**2. what was delivered**\n\nlocal answer"
    )


def test_a_question_that_retrieved_nothing_says_so_without_a_model_call():
    empty = FakeRetriever([])
    search = VaultSearch(FakeRetriever(), comment_retriever=empty)
    writer = LocalWriter()
    graph = build_graph(
        claude_service=NeverClaude(), vault_search=search, external_search=NeverSearch(),
        generation_service=LocalWriter(), local_generation_service=writer,
    )
    out = asyncio.run(graph.ainvoke({"question": "anything", "source": "comments", "evidence": []}))
    assert writer.seen == []
    # Said where it looked, not the corpus path's generic line (2026-09-13).
    assert out["final_answer"] == "This isn't in the ClickUp task and Notion page comments."
    assert out["sources"] == []


def test_a_citation_names_the_document_not_its_storage_address():
    """A ClickUp attachment's address is a URL with a UUID in it. The chunker
    writes the document's own title into the chunk metadata; without carrying
    it through, every /clickup citation read as that URL."""
    named = RetrievedChunk(
        id="c1",
        text="412 deals moved with 0 errors.",
        source="https://app.clickup.com/t/t1?attachment=b3e79981-f011.docx",
        score=1.0,
        title="Northwind-Migration-Report.docx",
    )
    search = VaultSearch(FakeRetriever(), clickup_retriever=FakeRetriever([named]))
    writer = LocalWriter()
    graph = build_graph(
        claude_service=NeverClaude(), vault_search=search, external_search=NeverSearch(),
        generation_service=LocalWriter(), local_generation_service=writer,
    )

    out = asyncio.run(graph.ainvoke({
        "question": "how many deals moved", "source": "clickup", "evidence": [], "task_id": "t1",
    }))

    [source] = out["sources"]
    assert source["title"] == "Northwind-Migration-Report.docx"
    assert source["url"].startswith("https://app.clickup.com/t/t1"), "the link still opens the task"


def test_a_chunk_with_no_title_falls_back_to_its_address():
    plain = RetrievedChunk(id="c2", text="said on the task", source="https://x.y/a", score=1.0)
    search = VaultSearch(FakeRetriever(), comment_retriever=FakeRetriever([plain]))
    writer = LocalWriter()
    graph = build_graph(
        claude_service=NeverClaude(), vault_search=search, external_search=NeverSearch(),
        generation_service=LocalWriter(), local_generation_service=writer,
    )

    out = asyncio.run(graph.ainvoke({"question": "q", "source": "comments", "evidence": []}))

    assert out["sources"][0]["title"] == "https://x.y/a"
