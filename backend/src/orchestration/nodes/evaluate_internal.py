import asyncio

from claude.service import ClaudeService
from LLM.model import Evidence
from orchestration.state import VaultState


class EvaluateInternalNode:
    def __init__(self, claude_service: ClaudeService):
        self._claude_service = claude_service

    async def run(self, state: VaultState):
        planned_queries = state.get("planned_queries", [])
        internal_results = state.get("internal_results", [])
        contextualized_question = state.get("contextualized_question", "")

        evaluation_tasks = [
            self._claude_service.evaluate(
                contextualized_question=contextualized_question,
                query=query,
                chunks=chunks,
            )
            for query, chunks in zip(
                planned_queries,
                internal_results,
            )
        ]

        evaluations = await asyncio.gather(*evaluation_tasks)

        evidence = []

        document = state.get("document")

        if document is not None:
            for item in state.get("document_evidence", []):
                evidence.append(
                    Evidence(
                        source="document",
                        title=document.name,
                        url=None,
                        text=item,
                    )
                )

        seen_chunk_ids: set[str] = set()

        for evaluation, chunks in zip(
            evaluations,
            internal_results,
        ):
            for index in evaluation.usable_chunk_indices:
                chunk = chunks[index]

                if chunk.id in seen_chunk_ids:
                    continue

                seen_chunk_ids.add(chunk.id)

                evidence.append(
                    Evidence(
                        # `chunk.title` is what a person calls the document,
                        # written into the chunk's metadata by the chunker.
                        # Without it a citation reads as its storage address:
                        # [1] resolved to
                        # "https://knowledge.hubspot.com/workflows/create-workflows"
                        # rather than "Create workflows". Fixed for the ClickUp
                        # path in 936ab24; the corpus path kept the bug because
                        # it builds its evidence here instead.
                        source="internal",
                        title=chunk.title or chunk.source,
                        url=chunk.source,
                        text=chunk.text,
                    )
                )

        return {
            "evaluations": evaluations,
            "evidence": evidence,
        }
