"""A page's comments, as one document for the comments table.

The same design as clickup/comments.py, for the same two reasons: a single
comment is rarely the answer without its neighbours, and one markdown file per
page goes through the shared pipeline unchanged, with only the collection
naming it apart from ClickUp's threads in the same table.

The whole discussion is hashed together, so anything that changes it changes
the hash: a comment added, edited, or a thread resolved (resolved threads
simply drop out of the API response). Re-reading an unchanged discussion costs
one indexed lookup.
"""

from __future__ import annotations

import logging

from notion import config
from notion.documents import _page_scope, comment_thread_url
from notion.model import NotionComment, Page, PageDocument, document_key, when

log = logging.getLogger(__name__)


def comment_document(
    page: Page, comments: list[NotionComment], author_names: dict[str, str]
) -> PageDocument | None:
    """Build the discussion document, or None when nothing is worth keeping.

    None rather than an empty document, so a page whose comments are all
    filtered does not cost a retrievable row that says nothing.
    """
    usable: list[NotionComment] = []
    for comment in comments:
        if comment is None or not comment.text.strip():
            continue
        author = author_names.get(comment.author_id, "").strip().lower()
        if author and author in config.IGNORED_COMMENT_AUTHORS:
            continue
        usable.append(comment)

    if not usable:
        return None

    body_lines: list[str] = []
    threads_seen: set[str] = set()
    for comment in usable:
        author = author_names.get(comment.author_id, "") or "unknown"
        stamp = f" on {when(comment.created_ms)}" if when(comment.created_ms) else ""

        # The first comment of a discussion opens it; the rest are replies,
        # quoted so the model can tell an aside from a statement.
        is_reply = bool(comment.discussion_id) and comment.discussion_id in threads_seen
        if comment.discussion_id:
            threads_seen.add(comment.discussion_id)
        label = "replied" if is_reply else "wrote"
        prefix = "> " if is_reply else ""

        body_lines.append(f"**{author}** {label}{stamp}:")
        body_lines.append("")
        body_lines += [f"{prefix}{line}" for line in comment.text.strip().splitlines()]
        body_lines.append("")

    body = "\n".join(body_lines)
    if config.MIN_COMMENT_CHARS and len(body.strip()) < config.MIN_COMMENT_CHARS:
        log.debug("comments on %s total %d characters, below the floor", page.id, len(body.strip()))
        return None

    return PageDocument(
        key=document_key(page, "comments"),
        source_url=comment_thread_url(page),
        title=f"{page.title} (discussion)",
        markdown=_header(page, len(usable)) + "\n" + body + "\n",
        page_id=page.id,
        kind="comments",
        metadata={
            **_page_scope(page),
            "document_kind": "page-comments",
            "notion_comment_count": len(usable),
        },
    )


def _header(page: Page, count: int) -> str:
    """Which page this discussion belongs to.

    A comment chunk retrieved on its own has to say what it is about, or
    "she confirmed Thursday" arrives with no context to judge it by.
    """
    lines = [f"# Discussion on: {page.title}", ""]
    if page.parent_title:
        lines.append(f"Parent: {page.parent_title}")
    if page.has_status and page.status_name:
        lines.append(f"Status: {page.status_name}")
    lines.append(f"Comments: {count}")
    lines.append(f"Source: {page.url}")
    lines.append("")
    return "\n".join(lines)
