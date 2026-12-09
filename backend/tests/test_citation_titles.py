"""A citation names the document, not its storage address.

`RetrievedChunk.title` is what a person calls the document: the article's
headline, the attachment's filename, the task's name. The chunker writes it
into the chunk's metadata precisely so a citation can use it.

Two places built their evidence with `title=chunk.source` instead, so `[1]`
resolved to "https://knowledge.hubspot.com/workflows/create-workflows" rather
than "Create workflows". The ClickUp path was fixed in 936ab24; these two kept
the bug because they build evidence of their own. Nothing had a test, which is
why one fix did not carry.

One of the two was `rag.service`, which nothing in the running system called:
`main.py` was its only consumer and the answer graph replaced it. Both were
removed in the production-hardening pass, and with them the class that tested
the unreachable copy.
"""

from __future__ import annotations

import asyncio

from claude.model import ClaudeEvaluation
from orchestration.nodes.evaluate_internal import EvaluateInternalNode
from retrieve.hybrid_retriever import _title_of
from retrieve.model import RetrievedChunk
from review.model import InformationNeed
from review.research.service import ResearchService

URL = "https://knowledge.hubspot.com/workflows/create-workflows"


def chunk(**overrides) -> RetrievedChunk:
    fields = {
        "id": "c1", "text": "How to create a workflow.", "source": URL,
        "score": 0.013, "title": "Create workflows",
    }
    fields.update(overrides)
    return RetrievedChunk(**fields)


class FakeClaude:
    """Stands in for the evaluator, which is a subprocess and a network call."""

    def __init__(self, usable: list[int]):
        self._usable = usable

    async def evaluate(self, *, contextualized_question, query, chunks):
        return ClaudeEvaluation(
            query=query, usable_chunk_indices=self._usable, missing_information=[]
        )


class FakeVaultSearch:
    """Stands in for retrieval, which is Ollama and two Postgres queries."""

    def __init__(self, chunks: list[RetrievedChunk]):
        self._chunks = chunks

    async def run(self, request):
        return self._chunks


def evidence_from(chunks: list[RetrievedChunk], usable: list[int]):
    node = EvaluateInternalNode(FakeClaude(usable))
    state = {
        "planned_queries": ["how do I create a workflow"],
        "internal_results": [chunks],
        "contextualized_question": "how do I create a workflow",
    }
    return asyncio.run(node.run(state))["evidence"]


class TestTheCorpusPath:
    def test_the_citation_carries_the_document_name(self):
        found = evidence_from([chunk()], [0])

        assert found[0].title == "Create workflows"

    def test_the_url_is_still_the_url(self):
        """The title is what a person reads; the link still has to work."""
        found = evidence_from([chunk()], [0])

        assert found[0].url == URL

    def test_a_chunk_with_no_recorded_title_falls_back_to_its_address(self):
        """Better a URL than an empty citation: the older corpus rows predate
        the chunker writing a title, and an answer citing "" is worse than one
        citing a link."""
        found = evidence_from([chunk(title="")], [0])

        assert found[0].title == URL

    def test_a_chunk_the_evaluator_rejected_is_not_cited(self):
        found = evidence_from([chunk(), chunk(id="c2", title="Something else")], [0])

        assert [item.title for item in found] == ["Create workflows"]


class TestTheReviewersResearchPath:
    """The second of the two the docstring above names, and still live.

    `/review-document` researches each open information need against the same
    corpus and builds its own evidence in `review/research/service.py`, so the
    936ab24 fix did not reach it either. Its citations read as URLs until the
    production-hardening pass.
    """

    @staticmethod
    def _service(chunks, usable):
        service = ResearchService.__new__(ResearchService)
        service._vault_search = FakeVaultSearch(chunks)
        service._external_search = None
        service._claude_service = FakeClaude(usable)
        service._search_semaphore = asyncio.Semaphore(1)
        return service

    def _evidence(self, chunks, usable=(0,)):
        service = self._service(chunks, list(usable))
        need = InformationNeed(
            question="how do I create a workflow",
            why="the document assumes workflows exist on this tier",
            research_query="how do I create a workflow",
        )
        return asyncio.run(service.internal_search(need)).evidence

    def test_the_citation_carries_the_document_name(self):
        found = self._evidence([chunk()])

        assert found[0].title == "Create workflows"
        assert found[0].url == URL

    def test_a_chunk_with_no_recorded_title_falls_back_to_its_address(self):
        found = self._evidence([chunk(title="")])

        assert found[0].title == URL


class TestWhereTheTitleComesFrom:
    """The scraped corpus mostly has no metadata title and a slug for a storage
    name, so without the heading path a citation read
    "crm_properties_create-and-edit-properties"."""

    def test_the_metadata_title_wins(self):
        row = {"metadata": {"title": "Filename.pdf"}, "header_path": ["H1"]}

        assert _title_of(row) == "Filename.pdf"

    def test_then_the_page_heading(self):
        row = {
            "metadata": {"chunk_kind": "prose"},
            "header_path": ["Create and edit properties", "Create a custom property"],
            "source_name": "crm_properties_create-and-edit-properties",
        }

        assert _title_of(row) == "Create and edit properties"

    def test_then_the_storage_name(self):
        row = {"metadata": {}, "header_path": [], "source_name": "notes.txt"}

        assert _title_of(row) == "notes.txt"
