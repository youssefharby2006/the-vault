import asyncio
from orchestration.state import VaultState
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch

class InternalSearchNode:
    def __init__(
        self,
        vault_search: VaultSearch,
        max_concurrent_retrievals: int = 3,
    ):
        self._vault_search = vault_search
        self._semaphore = asyncio.Semaphore(max_concurrent_retrievals)

    async def _search(self, query: str, source: str):
        async with self._semaphore:
            return await self._vault_search.run(
                VaultSearchRequest(query, 5, source)
            )

    async def run(self, state: VaultState):
        source = state.get("source") or "documents"

        search_tasks = [
            self._search(query, source)
            for query in state.get("planned_queries",[])
        ]

        results = await asyncio.gather(*search_tasks)

        return {
            "internal_results": results
        }