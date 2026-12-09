"""Retrieve for a question that must stay on this machine, and hand the
chunks straight to the local writer.

The corpus path plans with Claude, judges the retrieved chunks with Claude and
falls back to the web. None of that may see ClickUp work, so `/comments` and
`/clickup` take this node instead: one retrieval per question, the question
itself as the query, the retrieved chunks as the evidence, no model between
retrieval and the local writer. Fewer judgements, but every word stays here.

Several questions are retrieved one after another and kept apart, so the
writer can answer each on its own evidence while the source list stays one.
`queries` arrives already divided by the planner (DivideQuestionsNode).
"""

from __future__ import annotations

import logging

from LLM.model import Evidence
from orchestration.state import VaultState, queries_of
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch

log = logging.getLogger(__name__)


class LocalSearchNode:
    def __init__(self, vault_search: VaultSearch, top_k: int = 8):
        self._vault_search = vault_search
        self._top_k = top_k

    async def run(self, state: VaultState) -> dict:
        source = state.get("source") or "documents"
        task_id = state.get("task_id") or None
        queries = queries_of(state)
        refusals = state.get("refusals") or {}
        groups = []
        for query in queries:
            if query in refusals:
                # Answered with its refusal; nothing to look up.
                groups.append([])
                continue
            groups.append(
                await self._vault_search.run(
                    VaultSearchRequest(query, self._top_k, source, task_id=task_id)
                )
            )

        evidence_by_query = [
            [
                Evidence(
                    source="internal",
                    title=chunk.title or chunk.source,
                    url=chunk.source,
                    text=chunk.text,
                    source_pipeline=chunk.source_pipeline,
                )
                for chunk in chunks
            ]
            for chunks in groups
        ]

        log.info(
            "local retrieval for %s: %s chunk(s) over %d question(s)%s",
            source,
            [len(chunks) for chunks in groups],
            len(queries),
            f" on task {task_id}" if task_id else "",
        )

        return {
            # The writer answers one question per entry of `queries`.
            "queries": list(queries),
            "planned_queries": list(queries),
            "internal_results": groups,
            "evidence": [item for group in evidence_by_query for item in group],
            "evidence_by_query": evidence_by_query,
        }
