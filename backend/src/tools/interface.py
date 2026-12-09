from typing import Any, Protocol


class SearchClient(Protocol):
    def search(self, *, query: str, max_results: int) -> dict[str, Any]: ...
