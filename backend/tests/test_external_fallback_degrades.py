"""A missing or failing web search degrades the answer, never breaks it."""

from __future__ import annotations

import asyncio

from orchestration.nodes.external_search import ExternalSearchNode
from orchestration.nodes.review_external import ReviewExternalNode
from tools.model import ExternalEvidence, ExternalSearchResponse


class NoKeySearch:
    def search(self, query):
        raise RuntimeError("TAVILY_API_KEY is required when external search is needed.")


class CountingClaude:
    def __init__(self):
        self.calls = 0

    async def review_external_evidence(self, question, missing_information, external_results):
        self.calls += 1
        return []


def test_a_search_that_cannot_run_yields_empty_results_not_an_error():
    out = asyncio.run(ExternalSearchNode(NoKeySearch()).run({"missing_information": ["a", "b"]}))
    assert [r.query for r in out["external_results"]] == ["a", "b"]
    assert all(r.results == [] for r in out["external_results"])


def test_nothing_to_review_costs_no_claude_call():
    claude = CountingClaude()
    out = asyncio.run(ReviewExternalNode(claude).run({
        "contextualized_question": "q", "missing_information": ["a"],
        "external_results": [ExternalSearchResponse(query="a", results=[])],
    }))
    assert claude.calls == 0 and out == {"external_reviews": [], "evidence": []}


class FailingClaude:
    def __init__(self, error: Exception):
        self.error = error

    async def review_external_evidence(self, question, missing_information, external_results):
        raise self.error


RESULTS = [ExternalSearchResponse(query="a", results=[
    ExternalEvidence(id="W1", text="t", source_type="external", title="T", url="https://x")
])]


def test_a_review_that_cannot_be_parsed_degrades_to_internal_evidence(caplog):
    """Seen on the VM 2026-09-15: a non-JSON reply failed the whole question."""
    for error in (ValueError("Claude returned invalid JSON: Expecting value"),
                  RuntimeError("Claude external review failed.")):
        caplog.clear()
        with caplog.at_level("WARNING"):
            out = asyncio.run(ReviewExternalNode(FailingClaude(error)).run({
                "contextualized_question": "q", "missing_information": ["a"],
                "external_results": RESULTS,
            }))
        assert out == {"external_reviews": [], "evidence": []}
        assert any("answering from internal evidence" in r.message for r in caplog.records)
        assert not any(r.levelname == "ERROR" for r in caplog.records)


def test_real_results_are_still_reviewed():
    claude = CountingClaude()
    asyncio.run(ReviewExternalNode(claude).run({
        "contextualized_question": "q", "missing_information": ["a"],
        "external_results": [ExternalSearchResponse(query="a", results=[
            ExternalEvidence(id="W1", text="t", source_type="external", title="T", url="https://x")
        ])],
    }))
    assert claude.calls == 1
