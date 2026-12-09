"""Decide what on a page is a document, and build it.

Eligibility is decided in two places, as for ClickUp. The parent allowlist
keeps whole databases or sections of the workspace out. The status gate and
the content check keep the unfinished and the empty ones out of what
survives.

Every document gets a context header before its body. A chunk retrieved six
months later arrives with no surroundings, and "which page, under what, in
what state" is what a consultant needs to judge whether it applies.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from notion import config
from notion.model import FileBlock, Page, PageDocument, document_key, when

log = logging.getLogger(__name__)


class SkipSink(Protocol):
    """Where a skipped file is counted, so the poll report says it happened."""

    def file_skipped(self, reason: str) -> None: ...


def page_in_scope(page: Page) -> bool:
    """With scope filters, only direct database children are supported."""
    if not config.ALLOWED_PARENT_IDS and not config.BLOCKED_PARENT_IDS:
        return True
    if page.parent_type != "database_id" or not page.parent_id:
        return False
    if page.parent_id in config.BLOCKED_PARENT_IDS:
        return False
    if config.ALLOWED_PARENT_IDS:
        return page.parent_id in config.ALLOWED_PARENT_IDS
    return True


def page_is_eligible(page: Page) -> tuple[bool, str]:
    """Whether this page can produce documents, and why not when it cannot."""
    if page.archived:
        return False, "archived or in the trash"
    if not page.is_finished:
        return False, f"status {page.status_name!r} is not a finished status"
    if not page_in_scope(page):
        return False, f"parent {page.parent_id} is not in scope"
    return True, ""


def context_header(page: Page, *, file_name: str = "") -> str:
    """Provenance, in the indexed text itself.

    In the text rather than only in metadata because retrieval scores against
    content and the generated tsvector, and because the model answering the
    question sees the chunk, not the row. The parent's name is there because
    a page called "Checklist" means nothing without the database it sits in.
    """
    lines = [f"# {page.title}", ""]
    if file_name:
        lines.append(f"Attachment: {file_name}")
    if page.parent_title:
        if page.parent_type == "database_id":
            lines.append(f"Project: {page.parent_title}")
        else:
            lines.append(f"Parent: {page.parent_title} (https://www.notion.so/{page.parent_id})")
    if page.has_status and page.status_name:
        lines.append(f"Status: {page.status_name}")
    edited = when(page.last_edited_ms)
    if edited:
        lines.append(f"Last edited: {edited}")
    lines.append(f"Source: {page.url}")
    lines.append("")
    return "\n".join(lines)


def _page_scope(page: Page) -> dict[str, Any]:
    """The page-level keys every Notion document carries, in one order."""
    scope: dict[str, Any] = {
        "notion_page_id": page.id,
        "notion_page_title": page.title,
        "notion_parent_type": page.parent_type,
        "notion_parent_id": page.parent_id,
        "notion_parent_title": page.parent_title,
        "notion_status": page.status_name,
        # Which version of the page this was read from. The poll compares it
        # under the lock, so an older read never replaces a newer write.
        "notion_last_edited": page.last_edited_ms,
        "sensitivity": page.sensitivity or config.SENSITIVITY,
    }
    for key, value in page.extra.items():
        scope.setdefault(f"notion_{key}", value)
    return scope


def file_source_url(page: Page, block: FileBlock) -> str:
    """The identity of one upload: the page's link plus the block id.

    A query parameter rather than a fragment, so `/notion <page>` narrows to
    it with the same `prefix?%` match a ClickUp attachment uses. Notion
    ignores the parameter and still opens the page.
    """
    return f"{page.url}?file={config.normalise_id(block.block_id)}"


def comment_thread_url(page: Page) -> str:
    """The identity of a page's discussion: one spelling, for writer and pruner."""
    return f"{page.url}?comments=1"


def page_document(
    page: Page, markdown: str, *, report: SkipSink | None = None
) -> PageDocument | None:
    """The page's own body, when there is enough of it to be worth indexing."""
    body = (markdown or "").strip()
    if not body:
        return None
    if config.MIN_PAGE_CHARS and len(body) < config.MIN_PAGE_CHARS:
        return None
    if config.MAX_DOCUMENT_CHARS and len(body) > config.MAX_DOCUMENT_CHARS:
        reason = (
            f"{page.url}: {len(body):,} characters is over the "
            f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (NOTION_MAX_DOCUMENT_CHARS)"
        )
        log.warning("skipping %s", reason)
        if report is not None:
            report.file_skipped(reason)
        return None

    return PageDocument(
        key=document_key(page, "page"),
        source_url=page.url,
        title=page.title,
        markdown=context_header(page) + "\n" + body,
        page_id=page.id,
        kind="page",
        metadata={**_page_scope(page), "document_kind": "notion-page"},
    )


def file_document(page: Page, block: FileBlock, markdown: str) -> PageDocument:
    """One parsed upload, ready to store, beside the page body.

    The identity carries the block id, so replacing one file on a page leaves
    the others alone.
    """
    return PageDocument(
        key=document_key(page, f"file-{config.normalise_id(block.block_id)}"),
        source_url=file_source_url(page, block),
        title=block.name or page.title,
        markdown=context_header(page, file_name=block.name) + "\n" + markdown,
        page_id=page.id,
        kind="file",
        metadata={
            **_page_scope(page),
            "document_kind": "page-file",
            "notion_block_id": config.normalise_id(block.block_id),
            "file_name": block.name,
            "file_extension": block.extension,
        },
    )


def is_indexed_upload(block: FileBlock) -> bool:
    """Whether the poll indexes this upload's text."""
    return block.extension in config.SUPPORTED_EXTENSIONS


def eligible_files(page: Page, blocks: list[FileBlock], report: SkipSink | None = None) -> list[FileBlock]:
    """The uploads worth downloading, with every skip logged and counted.

    Identifiers only in the messages (FR-30): a file's name is often a
    client's.
    """
    keep: list[FileBlock] = []
    for block in blocks:
        where = file_source_url(page, block)
        if not is_indexed_upload(block):
            reason = (
                f"{where}: .{block.extension or '?'} is not an indexed type "
                "(NOTION_SUPPORTED_EXTENSIONS); it stays on the page in Notion"
            )
            log.info("skipping %s", reason)
            if report is not None:
                report.file_skipped(reason)
            continue
        if not block.url:
            reason = f"{where}: no download url in the payload"
            log.warning("skipping %s", reason)
            if report is not None:
                report.file_skipped(reason)
            continue
        keep.append(block)
    return keep
