"""What a Notion page links to outside Notion, as references.

The same idea as clickup/references.py: what the index cannot hold is what
lives elsewhere, the Google Sheet in the page, the Loom in the discussion,
the web page somebody linked. Those are recorded in the shared reference
table under `origin = 'notion'`, keyed on the page the way ClickUp's are
keyed on the task, so `/attachment` can open them.

Links to other Notion pages are navigation, not documents, and are left out
the way ClickUp leaves out links to its own tasks. An upload Notion hosts
that the poll does not index is left out too: its download link expires
within the hour and nothing could open it later.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from attachments import links
from attachments import store as reference_store
from attachments.model import PROVIDER_LABELS, Reference, ReferenceDiff, TaskFacts
from notion import config
from notion.model import NotionComment, Page, page_id_from_url

log = logging.getLogger(__name__)

# Where Notion keeps the bytes of an upload. A link there is an upload, and
# the poll's business, never a reference.
_NOTION_FILE_HOSTS = ("amazonaws.com", "notion-static.com", "notionusercontent.com")

# A ClickUp task, list or view link is navigation there too; a ClickUp Doc is
# a document and stays.
_EXCLUDED_PROVIDERS = frozenset({"clickup", "clickup_app"})


def facts_for(page: Page) -> TaskFacts:
    """The page as the reference table's task columns describe it."""
    return TaskFacts(
        task_id=page.id,
        task_url=page.url,
        task_name=page.title,
        list_id=page.parent_id,
        list_name=page.parent_title,
    )


def is_notion_link(url: str) -> bool:
    """A link into Notion itself: another page, or a file Notion hosts."""
    if page_id_from_url(url) is not None:
        return True
    host = urlsplit(url).netloc.lower()
    return host.endswith(_NOTION_FILE_HOSTS) or host.endswith(("notion.so", "notion.site"))


def _title_for_link(url: str, provider: str) -> str:
    if provider == "web":
        host = url.split("/", 3)[2] if "//" in url else url
        return f"Web page ({host})"
    return PROVIDER_LABELS.get(provider, "Link")


def _from_link(
    page: Page, url: str, *, text: str, found_in: str, comment_id: str = ""
) -> Reference:
    provider, kind = links.classify(url)
    return Reference(
        reference_id=links.link_reference_id(page.id, url),
        task_id=page.id,
        task_url=page.url,
        task_name=page.title,
        list_id=page.parent_id,
        list_name=page.parent_title,
        kind=kind,
        provider=provider,
        # What the page calls the link, when it names it, so "the shared
        # reference doc" finds it; the provider's label otherwise.
        title=links.link_label(text, url) or _title_for_link(url, provider),
        url=url,
        found_in=found_in,
        comment_id=comment_id,
        origin=config.ORIGIN,
    )


def references_for(
    page: Page, markdown: str, comments: list[NotionComment] | None
) -> list[Reference]:
    """Every external link on this page and in its discussion, each once.

    A link that appears in both the body and a comment is recorded where it
    was seen first.
    """
    found: dict[str, Reference] = {}

    def add_links(text: str, found_in: str, comment_id: str = "") -> None:
        for url in links.extract_urls(text):
            if url in found or is_notion_link(url):
                continue
            provider, _ = links.classify(url)
            if provider in _EXCLUDED_PROVIDERS:
                continue
            found[url] = _from_link(
                page, url, text=text, found_in=found_in, comment_id=comment_id
            )

    add_links(markdown or "", "description")
    for comment in comments or []:
        add_links(comment.text, "comment", comment.id)

    return list(found.values())


def sync_page_references(
    page: Page, markdown: str, comments: list[NotionComment] | None
) -> ReferenceDiff:
    """Record what the page carries now. `comments` None means not read."""
    return reference_store.sync_task(
        facts_for(page),
        references_for(page, markdown, comments),
        comments_seen=comments is not None,
        origin=config.ORIGIN,
    )


def withdraw_page_references(page: Page) -> ReferenceDiff:
    """Mark every live reference on a page that has left scope as removed."""
    return reference_store.sync_task(
        facts_for(page), [], comments_seen=True, origin=config.ORIGIN
    )
