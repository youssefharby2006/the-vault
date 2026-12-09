from typing import Protocol


class Embedder(Protocol):
    def embed_text(self, text: str) -> str: ...
