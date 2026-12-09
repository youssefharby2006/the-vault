"""Retrieval as the graph sees it.

Holds one retriever per corpus. Which one answers is decided before the graph
runs, from the command the person typed, and travels through the state as a
plain string. No model chooses it.

A missing comments retriever is not an error: the deployment may not have the
table, and a `/work` question then returns nothing rather than falling back to
the documents, which would answer a question about the discussion with the
documentation and look like it had worked.

A named task or page narrows retrieval to the rows whose source_path starts
with its address. Everything a ClickUp task produced shares the task URL,
and everything a Notion page produced shares the page URL; which one an id
names is decided by its shape (`source_prefix_for`), so `/comments`, which
reads both connectors' discussions, narrows correctly to either.
"""

import asyncio
import logging

from notion.model import PAGE_ID_RE, page_url
from retrieve.hybrid_retriever import HybridRetriever
from retrieve.model import RetrievedChunk
from tools.model import VaultSearchRequest

log = logging.getLogger(__name__)


def source_prefix_for(task_id: str) -> str:
    """The source_path prefix a named task or page narrows to.

    A Notion page id is 32 hex digits; a ClickUp task id is shorter and
    always carries a letter, so the two never collide.
    """
    if PAGE_ID_RE.match(task_id):
        return page_url(task_id)
    return f"https://app.clickup.com/t/{task_id}"


class VaultSearch:
    def __init__(
        self,
        retriever: HybridRetriever,
        comment_retriever: HybridRetriever | None = None,
        clickup_retriever: HybridRetriever | None = None,
        notion_retriever: HybridRetriever | None = None,
        docs_retriever: HybridRetriever | None = None,
    ):
        self._retrievers: dict[str, HybridRetriever] = {"documents": retriever}
        if comment_retriever is not None:
            self._retrievers["comments"] = comment_retriever
        if clickup_retriever is not None:
            self._retrievers["clickup"] = clickup_retriever
        if notion_retriever is not None:
            self._retrievers["notion"] = notion_retriever
        if docs_retriever is not None:
            self._retrievers["docs"] = docs_retriever

    def supports(self, source: str) -> bool:
        return source in self._retrievers

    async def run(self, request: VaultSearchRequest) -> list[RetrievedChunk]:
        retriever = self._retrievers.get(request.source)

        if retriever is None:
            log.warning(
                "no retriever for source %r; returning nothing rather than "
                "answering from the wrong corpus",
                request.source,
            )
            return []

        source_prefix = source_prefix_for(request.task_id) if request.task_id else None

        return await asyncio.to_thread(
            retriever.retrieve,
            request.query,
            request.top_k,
            source_prefix=source_prefix,
        )
