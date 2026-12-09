from collections.abc import Iterator
from typing import Protocol

from claude.model import ClaudeRequest, ClaudeResponse


class ClaudeClient(Protocol):
    async def run(self, request: ClaudeRequest) -> ClaudeResponse:
        ...

    def stream(self, request: ClaudeRequest) -> Iterator[str]:
        ...
