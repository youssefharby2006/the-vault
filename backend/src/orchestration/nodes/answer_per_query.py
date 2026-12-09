"""One answer per question, on one source list, streamed like the corpus answer.

The same event contract as FinalStreamNode: a stage, the sources exactly once,
then tokens. Several questions share one source list, each answer's evidence
numbered from where the previous one's ended, so every marker the writer
produces resolves in the list the page shows. A single question keeps the
plain shape: no heading, no numbering.

Subclasses say what a source is called, what to write when a question has no
evidence, and what goes at the end. Nothing here is redacted or restored: on
every route that uses this node the evidence was gathered on this machine and
the answer is written on it (ADR-004).
"""

from __future__ import annotations

from langgraph.config import get_stream_writer

from generation.service import GenerationService
from LLM.model import Evidence
from orchestration.nodes.final_stream import INSUFFICIENT_EVIDENCE_ANSWER
from orchestration.state import VaultState, queries_of


def _stream_writer():
    """The graph's writer, or a no-op when there is no graph.

    get_stream_writer raises outside a runnable context, which is where the
    node's unit tests call it from. A node that cannot report progress should
    still be able to do its work.
    """
    try:
        return get_stream_writer()
    except RuntimeError:
        return lambda _event: None


class AnswerPerQueryNode:
    """Write one answer per question from `evidence_by_query`."""

    not_configured = "Answering is not configured on this deployment."

    def __init__(
        self,
        generation_service: GenerationService | None,
        *,
        max_tokens: int | None = None,
    ):
        self._generation_service = generation_service
        self._max_tokens = max_tokens

    # ---------------------------------------------------------------- hooks

    def title_for(self, state: VaultState, item: Evidence) -> str:
        """What the citation calls this piece of evidence."""
        return item.title

    def empty_answer(self, state: VaultState, position: int) -> str:
        """What to write for a question that gathered no evidence."""
        return INSUFFICIENT_EVIDENCE_ANSWER

    def footer(self, state: VaultState) -> str:
        """What ends the answer, after every question. Empty for nothing."""
        return ""

    def rules_for(self, state: VaultState) -> str | None:
        """Rules this route's writer gets on top of the shared ones. None for none."""
        return None

    # ------------------------------------------------------------------ run

    def run(self, state: VaultState) -> dict[str, object]:
        writer = _stream_writer()

        queries = queries_of(state)

        by_query: list[list[Evidence]] = list(state.get("evidence_by_query") or [])
        if not by_query and len(queries) == 1:
            # One question and no split: `evidence` is its one group.
            by_query = [list(state.get("evidence", []))]
        if len(by_query) != len(queries):
            # Every node that feeds this one (LocalSearchNode,
            # ReadAttachmentsNode) sizes evidence_by_query to queries. A
            # mismatch is a wiring bug, and padding it would file every passage
            # under the first question and drop the rest.
            raise ValueError(
                f"evidence_by_query has {len(by_query)} group(s) for {len(queries)} question(s)"
            )

        # One source list for every answer, and one entry per document rather
        # than per passage. A file read window by window yields a passage for
        # every window that had something in it, and numbering those
        # separately put twenty-five identical links under one answer. What a
        # reader wants from a citation is which document the claim came from,
        # not which pass over it found the sentence.
        #
        # A document keeps its number across questions too, so the second
        # answer citing the same file cites the same marker.
        sources: list[dict] = []
        marker_of: dict[tuple[str, str, str | None], int] = {}
        markers_by_query: list[list[int]] = []

        for group in by_query:
            markers: list[int] = []
            for item in group:
                title = self.title_for(state, item)
                key = (item.url or "", title, item.source_pipeline)
                marker = marker_of.get(key)
                if marker is None:
                    marker = len(sources) + 1
                    marker_of[key] = marker
                    sources.append({
                        "id": marker,
                        "title": title,
                        "source": item.source,
                        "url": item.url,
                    })
                    if item.source_pipeline:
                        sources[-1]["source_pipeline"] = item.source_pipeline
                markers.append(marker)
            markers_by_query.append(markers)

        writer({"event": "stage", "data": {"stage": "generating", "message": "Generating answer"}})
        writer({"event": "sources", "data": {"sources": sources}})

        pieces: list[str] = []

        def emit(text: str) -> None:
            if text:
                pieces.append(text)
                writer({"event": "token", "data": {"text": text}})

        several = len(queries) > 1
        refusals = state.get("refusals") or {}
        rules = self.rules_for(state)

        for position, (query, group) in enumerate(zip(queries, by_query, strict=True)):
            if several:
                emit(("\n\n" if position else "") + f"**{position + 1}. {query}**\n\n")
                writer({
                    "event": "stage",
                    "data": {
                        "stage": "generating",
                        "message": f"Generating answer {position + 1} of {len(queries)}",
                    },
                })

            if query in refusals:
                emit(refusals[query])
                continue

            if self._generation_service is None:
                emit(self.not_configured)
                continue

            if not group:
                emit(self.empty_answer(state, position))
                continue

            # Forwarded unchanged, the same as the corpus writer.
            for piece in self._generation_service.stream_answer(
                question=query,
                evidence=group,
                markers=markers_by_query[position],
                max_tokens=self._max_tokens,
                extra_rules=rules,
            ):
                emit(piece)

        emit(self.footer(state))

        return {"sources": sources, "final_answer": "".join(pieces)}
