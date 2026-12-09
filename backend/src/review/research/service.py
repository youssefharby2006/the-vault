from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from claude.service import ClaudeService
from LLM.model import Evidence
from review.model import InformationNeed
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch
from review.research.gate import external_gate
from tools.external_search import ExternalSearch

@dataclass(frozen=True)
class InternalResearchResult:
    need: InformationNeed
    evidence: list[Evidence] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)

    @property
    def sufficient(self) -> bool:
        return bool(self.evidence) and not self.missing_information

@dataclass (frozen=True)
class ResearchResult:
    need: InformationNeed
    evidence: list[Evidence] = field(default_factory=list)
    searched_externally: bool = False


class ResearchService:
    def __init__(
        self,
        vault_search: VaultSearch,
        external_search: ExternalSearch,
        claude_service: ClaudeService,
        max_concurrent_searches: int = 3,
    ):
        self._vault_search = vault_search
        self._external_search = external_search
        self._claude_service = claude_service
        self._search_semaphore = asyncio.Semaphore(
            max_concurrent_searches
        )

    async def internal_search(
        self,
        need: InformationNeed,
    ) -> InternalResearchResult:

        if need.research_query is None:
           return InternalResearchResult(need=need)

        async with self._search_semaphore:
            chunks = await self._vault_search.run(
                VaultSearchRequest(query=need.research_query)
            )

        evaluation = await self._claude_service.evaluate(
            contextualized_question=need.question,
            query=need.research_query,
            chunks=chunks
        )

        evidence = [
            Evidence(
                source="internal",
                # `chunk.title` is what a person calls the document, written
                # into the chunk's metadata by the chunker. Without it a
                # citation reads as its storage address: [1] resolved to
                # "https://knowledge.hubspot.com/workflows/create-workflows"
                # rather than "Create workflows". The corpus path was fixed in
                # 936ab24 and this one kept the bug, because the reviewer
                # builds its own evidence here.
                title=chunks[index].title or chunks[index].source,
                url=chunks[index].source,
                text=chunks[index].text
            )

            for index in evaluation.usable_chunk_indices
        ]

        return InternalResearchResult(
            need=need,
            evidence=evidence,
            missing_information=evaluation.missing_information
        )

    async def research(
            self,
            need: InformationNeed,
    ) -> ResearchResult:
        internal = await self.internal_search(need)

        if need.research_query is None:
            return ResearchResult(need=need)

        if internal.sufficient:
            return ResearchResult(
                need=need,
                evidence=internal.evidence,
                searched_externally=False
            )

        external_query = external_gate(need.research_query)

        if external_query is None:
            return ResearchResult(
                need=need,
                evidence=internal.evidence,
                searched_externally=False
            )

        external_response = await asyncio.to_thread(
            self._external_search.search, external_query
        )

        reviewed = await self._claude_service.review_external_evidence(
            question=need.question,
            missing_information=(
                internal.missing_information
                if internal.missing_information
                else [need.research_query]
            ),
            external_results=[external_response]
        )

        external_evidence = [
            Evidence(
                source="external",
                title=item.title,
                url=item.url,
                text=item.relevant_evidence
            )
            for item in reviewed
        ]

        return ResearchResult(
            need=need,
            evidence=[
                *internal.evidence,
                *external_evidence
            ],
            searched_externally=True
        )


