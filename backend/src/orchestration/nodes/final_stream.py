from langgraph.config import get_stream_writer

from generation.service import GenerationService
from orchestration.state import VaultState


INSUFFICIENT_EVIDENCE_ANSWER = (
    "There is not enough reviewed evidence to answer reliably."
)


class FinalStreamNode:
    def __init__(self, generation_service: GenerationService):
        self._generation_service = generation_service

    def run(self, state: VaultState) -> dict[str, object]:
        writer = get_stream_writer()
        evidence = state.get("evidence", [])

        sources = [
            {
                "id": index,
                "title": item.title,
                "source": item.source,
                "url": item.url,
            }
            for index, item in enumerate(evidence, start=1)
        ]

        # 1. Tell the UI which stage is active.
        writer({
            "event": "stage",
            "data": {
                "stage": "generating",
                "message": "Generating answer",
            },
        })

        # 2. Always emit sources exactly once, even when the list is empty.
        writer({
            "event": "sources",
            "data": {
                "sources": sources,
            },
        })

        # 3. Short circuit Ollama without reviewed evidence.
        if not evidence:
            writer({
                "event": "token",
                "data": {
                    "text": INSUFFICIENT_EVIDENCE_ANSWER,
                },
            })

            return {
                "sources": sources,
                "final_answer": INSUFFICIENT_EVIDENCE_ANSWER,
            }

        pieces: list[str] = []

        # 4. Forward every model piece unchanged.
        for piece in self._generation_service.stream_answer(
            question=state.get(
                "contextualized_question",
                state["question"],
            ),
            evidence=evidence,
            response_profile=state.get("response_profile", "default"),
        ):
            pieces.append(piece)

            writer({
                "event": "token",
                "data": {
                    "text": piece,
                },
            })

        # 5. Reconstruct the answer from exactly the pieces sent to the UI.
        return {
            "sources": sources,
            "final_answer": "".join(pieces),
        }
