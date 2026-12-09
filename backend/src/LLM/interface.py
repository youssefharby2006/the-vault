from typing import Protocol
from collections.abc import Iterator
from LLM.model import GenerationRequest, GenerationResponse

class ModelServer(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResponse:
        ...
#... means the method is not implemented in this class, but it is expected to be implemented in any class that inherits from this protocol.
    def stream(self, request: GenerationRequest) -> Iterator[str]:
        ...
    def health(self) -> bool:
        ...