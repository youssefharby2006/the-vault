from LLM.model import GenerationRequest, GenerationResponse
from collections.abc import Iterator

class FakeModelServer:
    def generate(self, request: GenerationRequest) -> GenerationResponse:
        return GenerationResponse(
            text="This is a fake response.",
            model="fake-model",
            input_tokens=10,
            output_tokens=5,
            finish_reason="stop"
    )

    def stream(self, request: GenerationRequest) -> Iterator[str]:
        yield "This "
        yield "is "
        yield "a "
        yield "fake "
        yield "answer."

    def health(self) -> bool:
        return True