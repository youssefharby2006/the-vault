import os
from collections.abc import Iterator, Sequence

from generation.prompt_builder import build_prompt_using_evidence
from LLM.interface import ModelServer
from LLM.model import Evidence, GenerationRequest, GenerationResponse, Message

# The writer's budget for one answer, in tokens. The request's own default of
# 1,024 cut a five-section answer off mid-sentence; the system degrades by
# queueing, never by truncating answers. 0 is no ceiling, which Ollama reads
# as -1.
MAX_TOKENS = int(os.environ.get("GENERATION_MAX_TOKENS", "4096") or 0)


def _budget(max_tokens: int | None) -> int:
    chosen = MAX_TOKENS if max_tokens is None else max_tokens
    return chosen if chosen > 0 else -1


class GenerationService:
    def __init__(self, model_server:ModelServer):
        self.model_server = model_server

    def answer(
            self,
            question: str,
            evidence: list[Evidence],
            history: list[Message] | None = None,
            response_profile: str = "default",
            *,
            max_tokens: int | None = None,
    ) -> GenerationResponse:
        prompt = build_prompt_using_evidence(
            question,
            evidence,
            history,
            response_profile,
        )

        request = GenerationRequest(prompt, max_tokens=_budget(max_tokens))

        return self.model_server.generate(request)

    def stream_answer(
            self,
            question: str,
            evidence: list[Evidence],
            history: list[Message] | None = None,
            response_profile: str = "default",
            *,
            first_marker: int = 1,
            markers: Sequence[int] | None = None,
            max_tokens: int | None = None,
            extra_rules: str | None = None,
    ) -> Iterator[str]:
        prompt = build_prompt_using_evidence(
            question,
            evidence,
            history,
            response_profile=response_profile,
            first_marker=first_marker,
            markers=markers,
            extra_rules=extra_rules,
        )

        request = GenerationRequest(prompt, max_tokens=_budget(max_tokens))

        yield from self.model_server.stream(request)

    def stream_messages(self, messages: list[Message]) -> Iterator[str]:
        """Stream from an already-built message list.

        For callers whose prompt is not a question over cited evidence. The
        reviewer builds its own messages, so it needs the model without the
        answer prompt wrapped around it, while still going through the
        ModelServer abstraction rather than reaching for a backend directly.
        """
        yield from self.model_server.stream(GenerationRequest(messages))
