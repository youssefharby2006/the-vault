"""Bring finished Notion pages into the Vault, once each, and again when they change.

One pass:

    cursor  ->  pages edited since it, oldest first
                  for each page, for each document it carries:
                      new       -> chunk, embed, insert
                      changed   -> chunk, embed, delete the old rows, insert
                      unchanged -> nothing
                  advance the cursor

Structurally clickup/sync.py with a page where it has a task. The three-way
decision is a content hash, not a timestamp; changed means replaced, not
merged; the cursor is a watermark over contiguous success, frozen strictly
below the first page a pass did not settle. Read that module's docstring for
why each of those holds, because every reason applies here unchanged.

What differs is what the source cannot tell us. Commenting on a page does not
move its last_edited_time, so the window never turns a page up for a new
comment; the re-check sweep (`recheck_pages`) is how those arrive. And a
Notion download link expires within the hour, so a file is fetched by the
poll that read its block and its address is never stored.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple, Protocol

import httpx
import psycopg

from attachments import config as attachments_config
from attachments.model import ReferenceDiff
from clickup.readers import UnreadableDocument, to_markdown
from ingestion_pipeline import inventory
from ingestion_pipeline.chunk import chunk_file
from ingestion_pipeline.embed import EmbeddingStopped, embed_chunk_file
from ingestion_pipeline.load_rows import delete_rows, write_rows
from ingestion_pipeline.locks import DocumentBusy, document_lock
from ingestion_pipeline.store import store_markdown
from notion import config
from notion.blocks import RenderedPage
from notion.client import FileTooLarge, NotionClient, NotionError, NotionStopped, PageGone
from notion.comments import comment_document
from notion.documents import (
    comment_thread_url,
    eligible_files,
    file_document,
    file_source_url,
    is_indexed_upload,
    page_document,
    page_is_eligible,
    page_in_scope,
)
from notion.export import ExportClient, ExportGone
from notion.model import FileBlock, NotionComment, Page, PageDocument
from notion.maintenance import maintenance_lock
from notion.references import sync_page_references, withdraw_page_references

log = logging.getLogger(__name__)


class Source(Protocol):
    """What the sync asks of a source: the live client, or the export folder."""

    def pages_edited_since(self, cursor_ms: int) -> list[Page]: ...
    def get_page(self, page_id: str) -> Page: ...
    def parent_title(self, parent_type: str, parent_id: str) -> str: ...
    def render_page(self, page_id: str) -> RenderedPage: ...
    def get_block(self, block_id: str) -> dict[str, Any]: ...
    def download_file(self, url: str, *, max_bytes: int | None = None) -> bytes: ...
    def comments_for(self, page_id: str) -> list[NotionComment]: ...
    def user_name(self, user_id: str) -> str: ...
    def close(self) -> None: ...


class Outcome(Enum):
    """What happened to one document, and whether the cursor may pass it."""

    INSERTED = "inserted"
    REPLACED = "replaced"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"  # permanent: will not succeed on a retry
    FAILED = "failed"  # transient: try again next poll

    @property
    def is_settled(self) -> bool:
        return self is not Outcome.FAILED


@dataclass
class SyncReport:
    """What one pass did. Returned rather than logged so callers can assert."""

    pages_seen: int = 0
    pages_eligible: int = 0
    inserted: int = 0
    replaced: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    removed: int = 0
    chunks_written: int = 0
    pages_rechecked: int = 0
    comments_written: int = 0
    comments_unchanged: int = 0
    comments_removed: int = 0
    references_added: int = 0
    references_removed: int = 0
    pages_visited: set[str] = field(default_factory=set)
    files_skipped: int = 0
    file_skips: list[str] = field(default_factory=list)
    cursor_before: int = 0
    cursor_after: int = 0
    deferred: int = 0
    errors: list[str] = field(default_factory=list)

    def record(self, outcome: Outcome) -> None:
        setattr(self, outcome.value, getattr(self, outcome.value) + 1)

    def file_skipped(self, reason: str) -> None:
        self.files_skipped += 1
        self.file_skips.append(reason)

    def summary(self) -> str:
        return (
            f"{self.pages_eligible}/{self.pages_seen} page(s) in scope: "
            f"{self.inserted} new, {self.replaced} replaced, "
            f"{self.unchanged} unchanged, {self.skipped} skipped, "
            f"{self.failed} failed, {self.removed} removed "
            f"({self.chunks_written} chunk(s))"
            + (
                f"; comments: {self.comments_written} written, "
                f"{self.comments_unchanged} unchanged, {self.comments_removed} removed"
                if (self.comments_written or self.comments_unchanged or self.comments_removed)
                else ""
            )
            + (
                f"; references: {self.references_added} added, {self.references_removed} removed"
                if (self.references_added or self.references_removed)
                else ""
            )
            + (f"; {self.pages_rechecked} page(s) rechecked" if self.pages_rechecked else "")
            + (f"; files skipped: {self.files_skipped}" if self.files_skipped else "")
            + (f", {self.deferred} deferred to the next poll" if self.deferred else "")
        )


# --------------------------------------------------------------- one document


def delete_source(dsn: str, collection: str, source_path: str) -> int:
    return delete_rows(
        dsn, table=config.DOCUMENT_TABLE, collection=collection, source_path=source_path,
        source_pipeline=config.ORIGIN,
    )


def _embedded(document: PageDocument, collection: str, *, stop: threading.Event | None = None) -> Path | None:
    """Store, chunk and embed one document. The embedded file, or None.

    None when a stage produced nothing usable, which is a permanent skip.
    Raises on a transient failure so the caller can freeze the cursor.
    """
    page_path = store_markdown(
        document.key,
        document.markdown,
        source_url=document.source_url,
        title=document.title,
        origin=config.ORIGIN,
        sensitivity=document.sensitivity,
    )
    if page_path is None:
        return None

    chunk_path = chunk_file(page_path)
    if chunk_path is None:
        log.warning("chunking produced nothing for %s", document.key)
        return None

    embedded_path = embed_chunk_file(
        chunk_path, collection=collection, title=document.title, stop=stop,
        metadata={**document.metadata, "origin": config.ORIGIN, "sensitivity": document.sensitivity},
    )
    if embedded_path is None:
        # embed_chunk_file swallows the Ollama error and returns None, so this
        # cannot tell "the model is down" from "the file was empty". Treated
        # as transient, because the expensive half is already done and a retry
        # that was not needed costs one hash comparison.
        raise RuntimeError(f"embedding produced nothing for {document.key}")
    return embedded_path


def _record(document: PageDocument, collection: str, chunk_count: int) -> None:
    """Write the inventory row that says this exact text is retrievable."""
    inventory.record(
        collection=collection,
        source_path=document.source_path,
        document_key=document.key,
        source_url=document.source_url,
        title=document.title,
        content_hash=document.content_hash,
        chunk_count=chunk_count,
        origin=config.ORIGIN,
        sensitivity=document.sensitivity,
        metadata=document.metadata,
    )


def _run_stages(document: PageDocument, *, stop: threading.Event | None = None) -> int:
    """Store, chunk, embed and write one page document. Returns chunks written."""
    embedded_path = _embedded(document, config.COLLECTION, stop=stop)
    if embedded_path is None:
        return 0
    return write_rows(
        embedded_path,
        inventory.dsn(),
        table=config.DOCUMENT_TABLE,
        source_pipeline=config.ORIGIN,
        collection=config.COLLECTION,
        source_path=document.source_path,
    )


def _run_comment_stages(document: PageDocument, *, stop: threading.Event | None = None) -> int:
    embedded_path = _embedded(document, config.COMMENT_COLLECTION, stop=stop)
    if embedded_path is None:
        return 0
    return write_rows(
        embedded_path,
        inventory.dsn(),
        table=config.COMMENT_TABLE,
        collection=config.COMMENT_COLLECTION,
        source_path=document.source_path,
    )


def _already_current(document: PageDocument, state) -> bool:
    """Whether the stored version makes this write pointless or harmful.

    The same text, or text read from an older version of the page than the
    one already stored. Asked once the lock is held, so the answer cannot
    change before the write.
    """
    if state is None:
        return False
    if state.content_hash == document.content_hash:
        return True
    mine = (document.metadata or {}).get("notion_last_edited")
    stored = (state.metadata or {}).get("notion_last_edited")
    return isinstance(mine, int) and isinstance(stored, int) and mine < stored


def ingest_document(
    document: PageDocument, *, stop: threading.Event | None = None, insert_only: bool = False,
) -> tuple[Outcome, int]:
    """Decide what this document needs, do it, and record it.

    The inventory row is written only after the chunks commit, so it means
    "this exact text is retrievable". A crash between the two leaves no row,
    and the next poll treats the document as new.

    `insert_only` seeds exports without overwriting an existing document;
    existence is checked again under the same lock used by live writers.
    Production callers enter through sync_once, which holds the maintenance
    lock against cleanup for the complete source read and write sequence.
    """
    state = inventory.lookup(config.COLLECTION, document.source_path)
    if state is not None and (insert_only or state.content_hash == document.content_hash):
        log.debug("unchanged, skipping: %s", document.source_path)
        return Outcome.UNCHANGED, 0

    replacing = state is not None
    try:
        with document_lock(document.source_path):
            current = inventory.lookup(config.COLLECTION, document.source_path)
            if (insert_only and current is not None) or _already_current(document, current):
                log.debug("already current, skipping: %s", document.source_path)
                return Outcome.UNCHANGED, 0
            chunk_count = _run_stages(document, stop=stop)
            if chunk_count:
                _record(document, config.COLLECTION, chunk_count)
    except DocumentBusy:
        # Another process holds it, which is no proof it is writing these
        # rows. Not settled: the cursor stays and the next poll re-reads.
        log.info("locked elsewhere, retrying next poll: %s", document.key)
        return Outcome.FAILED, 0

    if chunk_count == 0:
        log.warning("produced no chunks, not recording: %s", document.source_path)
        return Outcome.SKIPPED, 0
    if replacing:
        log.info("replaced %s (%d chunks)", document.source_path, chunk_count)
        return Outcome.REPLACED, chunk_count
    log.info("indexed %s (%d chunks)", document.source_path, chunk_count)
    return Outcome.INSERTED, chunk_count


# ------------------------------------------------------------------- one page


class FoundDocuments(NamedTuple):
    """What one page carries, as far as this pass could read it."""

    documents: list[PageDocument]
    # False only for a transient failure, which freezes the cursor.
    settled: bool
    # Addresses of documents the page still carries but this pass could not
    # read. What was indexed for them before is kept rather than pruned.
    retained: set[str]


def _failure_kind(err: BaseException) -> str:
    """What went wrong, in words that carry no client data (FR-30)."""
    if isinstance(err, (NotionError, ExportGone)):
        return f"{type(err).__name__}: {err}"
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, httpx.HTTPStatusError):
            return f"{type(err).__name__} (HTTP {cause.response.status_code})"
        cause = cause.__cause__ or cause.__context__
    return type(err).__name__


def with_parent_title(page: Page, client: Source, cache: dict[str, str] | None = None) -> Page:
    """The page with its parent's name filled in, for the provenance header.

    Cached per poll rather than per process: many rows share one database,
    and a cache that outlived the run would keep serving a name after
    somebody renamed the parent. Never raises except for a shutdown: a parent
    that cannot be read costs the header a label and nothing else.
    """
    if page.parent_title or not page.parent_id or page.parent_type not in ("page_id", "database_id"):
        return page
    if cache is not None and page.parent_id in cache:
        title = cache[page.parent_id]
    else:
        title = ""
        try:
            title = client.parent_title(page.parent_type, page.parent_id)
        except NotionStopped:
            raise
        except Exception as err:
            log.info("could not read parent %s of %s: %s", page.parent_id, page.id, err)
        if cache is not None:
            cache[page.parent_id] = title
    return Page(**{**page.__dict__, "parent_title": title})


def _fresh_url(client: Source, block: FileBlock) -> str:
    """A download URL read moments ago, since the one in the tree may have expired."""
    try:
        payload = client.get_block(block.block_id)
        details = payload.get(payload.get("type", ""), {})
        hosted = details.get("file") if isinstance(details, dict) else None
        url = hosted.get("url") if isinstance(hosted, dict) else None
        if isinstance(url, str) and url.strip():
            return url.strip()
    except NotionStopped:
        raise
    except Exception as err:
        log.info("could not re-read block %s, using the tree's url: %s", block.block_id, err)
    return block.url


def documents_for(page: Page, rendered: RenderedPage, client: Source, report: SyncReport) -> FoundDocuments:
    """Everything on this page worth indexing, and whether anything is worth a retry.

    One file failing removes that file and leaves the rest of the page alone.
    `settled` is what stops a transient failure becoming a permanent one:

        FileTooLarge        a verdict: the same file passes the ceiling next time
        UnreadableDocument  the bytes will not parse. They will not next time.
        PageGone            the block is off the page. Nothing to retry.
        NotionStopped       shutting down. Unsettled, and not an error.
        anything else       an outage. Freeze the cursor and come back to it.

    `retained` is the other half: a document the page still carries but this
    pass could not read keeps its last indexed version.
    """
    documents: list[PageDocument] = []
    retained: set[str] = set()
    settled = True

    body = page_document(page, rendered.markdown, report=report)
    if body is not None:
        documents.append(body)
    elif rendered.markdown.strip() and config.MAX_DOCUMENT_CHARS and len(rendered.markdown.strip()) > config.MAX_DOCUMENT_CHARS:
        retained.add(page.url)

    eligible = eligible_files(page, rendered.file_blocks, report)
    kept = {block.block_id for block in eligible}
    for block in rendered.file_blocks:
        if is_indexed_upload(block) and block.block_id not in kept:
            retained.add(file_source_url(page, block))

    for block in eligible:
        where = file_source_url(page, block)
        try:
            if isinstance(client, NotionClient):
                data = client.download_block_file(block.block_id, max_bytes=config.MAX_ATTACHMENT_BYTES)
            else:
                data = client.download_file(_fresh_url(client, block), max_bytes=config.MAX_ATTACHMENT_BYTES)
            markdown = to_markdown(data, block.extension, filename=block.name)
        except PageGone as err:
            log.info("file vanished before download: %s", err)
            continue
        except FileTooLarge as err:
            reason = f"{where}: {err} (NOTION_MAX_ATTACHMENT_BYTES)"
            log.warning("skipping %s", reason)
            report.file_skipped(reason)
            retained.add(where)
            continue
        except UnreadableDocument as err:
            reason = f"{where}: {err}"
            log.warning("cannot read file, skipping: %s", reason)
            report.file_skipped(reason)
            retained.add(where)
            continue
        except NotionStopped:
            return FoundDocuments([], False, retained)
        except Exception as err:
            message = f"{where}: download failed: {_failure_kind(err)}"
            log.warning(message)
            report.errors.append(message)
            settled = False
            continue

        if config.MIN_PARSED_CHARS and len(markdown.strip()) < config.MIN_PARSED_CHARS:
            reason = f"{where}: {len(markdown.strip())} characters of text, under NOTION_MIN_PARSED_CHARS"
            log.info("skipping %s", reason)
            report.file_skipped(reason)
            retained.add(where)
            continue
        if config.MAX_DOCUMENT_CHARS and len(markdown) > config.MAX_DOCUMENT_CHARS:
            reason = (
                f"{where}: {len(markdown):,} characters of text is over the "
                f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (NOTION_MAX_DOCUMENT_CHARS)"
            )
            log.warning("skipping %s", reason)
            report.file_skipped(reason)
            retained.add(where)
            continue

        documents.append(file_document(page, block, markdown))

    return FoundDocuments(documents, settled, retained)


def prune_removed_documents(page: Page, expected: set[str], report: SyncReport) -> bool:
    """Remove what this page used to produce and no longer does.

    Not inferring deletion from a failure (FR-25): the page was read
    successfully and genuinely no longer carries the document. Returns
    whether the check completed; a database that cannot be reached leaves the
    page unsettled rather than taking the poll down.
    """
    try:
        indexed = inventory.documents_by_metadata(config.COLLECTION, "notion_page_id", page.id)
    except Exception as err:
        message = f"could not check {page.id} for removed documents: {err}"
        log.warning(message)
        report.errors.append(message)
        return False

    stale = [state for state in indexed if state.source_path not in expected]
    if not stale:
        return True

    ceiling = config.MAX_REMOVALS_PER_POLL
    if ceiling and report.removed + len(stale) > ceiling:
        message = (
            f"refusing to remove {len(stale)} more document(s) for {page.id}: past the "
            f"{ceiling} per-poll ceiling. Check NOTION_ALLOWED_PARENT_IDS and NOTION_FINISHED_STATUSES."
        )
        log.error(message)
        report.errors.append(message)
        return False

    settled = True
    for state in stale:
        try:
            with document_lock(state.source_path):
                current = inventory.lookup(config.COLLECTION, state.source_path)
                if current is None or _stored_after(page, current):
                    continue
                delete_source(inventory.dsn(), config.COLLECTION, state.source_path)
                inventory.forget(config.COLLECTION, state.source_path)
        except Exception as err:
            message = f"could not remove {state.source_path}: {_failure_kind(err)}"
            log.warning(message)
            report.errors.append(message)
            settled = False
            continue
        report.removed += 1
        log.info("removed %s: the page no longer produces it", state.source_path)
    return settled


def _stored_after(page: Page, state) -> bool:
    stored = (state.metadata or {}).get("notion_last_edited")
    return isinstance(stored, int) and stored > page.last_edited_ms


# ------------------------------------------------------------------- comments


def _read_comments(page: Page, client: Source, report: SyncReport) -> list[NotionComment] | None:
    """The page's discussion, or None when it could not be read."""
    try:
        return client.comments_for(page.id)
    except NotionStopped:
        raise
    except Exception as err:
        message = f"{page.id}: could not read comments: {_failure_kind(err)}"
        log.warning(message)
        report.errors.append(message)
        return None


def _comments_for_page(page: Page, client: Source, report: SyncReport) -> tuple[list[NotionComment] | None, bool]:
    """Read the discussion once for everything that wants it.

    Returns (comments, readable). `readable` is False only when a fetch was
    needed and failed; a page nothing wants comments for is (None, True).
    """
    wanted = config.COMMENTS_ENABLED or attachments_config.ENABLED
    if not wanted or not page_in_scope(page):
        return None, True
    comments = _read_comments(page, client, report)
    return comments, comments is not None


def resolve_authors(comments: list[NotionComment], client: Source, cache: dict[str, str]) -> dict[str, str]:
    """Display names for every author in the thread, one request per new id."""
    for comment in comments:
        if comment.author_id and comment.author_id not in cache:
            try:
                cache[comment.author_id] = client.user_name(comment.author_id)
            except NotionStopped:
                raise
            except Exception:
                cache[comment.author_id] = ""
    return cache


def ingest_comments(
    page: Page,
    client: Source,
    report: SyncReport,
    *,
    comments: list[NotionComment] | None,
    authors: dict[str, str] | None = None,
    stop: threading.Event | None = None,
) -> bool:
    """Bring this page's discussion up to date. Returns whether it settled.

    Runs for every page the poll looks at, whether or not the page itself is
    eligible as a document, for ClickUp's two reasons: a page can be
    discussed for weeks while its body never moves, and the thinnest page
    can hold all its knowledge in the comments. Archived or out of scope
    removes as well as skips; an unfinished page keeps its discussion.
    """
    if not config.COMMENTS_ENABLED:
        return True
    if not page_in_scope(page) or page.archived:
        return _prune_comments(page, report)
    if comments is None:
        return False

    names = resolve_authors(comments, client, authors if authors is not None else {})
    document = comment_document(page, comments, names)
    if document is None:
        return _prune_comments(page, report)

    if config.MAX_DOCUMENT_CHARS and len(document.markdown) > config.MAX_DOCUMENT_CHARS:
        reason = (
            f"{page.id}/comments: {len(document.markdown):,} characters is over the "
            f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (NOTION_MAX_DOCUMENT_CHARS)"
        )
        log.warning("skipping %s", reason)
        report.file_skipped(reason)
        return True

    try:
        state = inventory.lookup(config.COMMENT_COLLECTION, document.source_path)
    except Exception as err:
        report.errors.append(f"{page.id}: comment inventory: {err}")
        return False
    if state is not None and state.content_hash == document.content_hash:
        report.comments_unchanged += 1
        return True

    try:
        with document_lock(document.source_path):
            current = inventory.lookup(config.COMMENT_COLLECTION, document.source_path)
            if _already_current(document, current):
                report.comments_unchanged += 1
                return True
            chunk_count = _run_comment_stages(document, stop=stop)
            if chunk_count:
                _record(document, config.COMMENT_COLLECTION, chunk_count)
    except DocumentBusy:
        log.info("locked elsewhere, retrying next poll: %s", document.key)
        return False
    except EmbeddingStopped:
        return False
    except Exception as err:
        report.errors.append(f"{document.source_path}: {err}")
        log.exception("comment ingest failed for %s", document.source_path)
        return False

    if chunk_count == 0:
        log.warning("comments produced no chunks: %s", document.source_path)
        return True
    report.comments_written += 1
    report.chunks_written += chunk_count
    log.info("indexed the discussion on %s (%d chunks)", page.id, chunk_count)
    return True


def _prune_comments(page: Page, report: SyncReport) -> bool:
    source_path = comment_thread_url(page)
    try:
        with document_lock(source_path):
            state = inventory.lookup(config.COMMENT_COLLECTION, source_path)
            if state is None or _stored_after(page, state):
                return True
            delete_rows(inventory.dsn(), table=config.COMMENT_TABLE, collection=config.COMMENT_COLLECTION, source_path=source_path)
            inventory.forget(config.COMMENT_COLLECTION, source_path)
    except Exception as err:
        report.errors.append(f"{source_path}: could not remove comments: {_failure_kind(err)}")
        return False
    report.comments_removed += 1
    log.info("removed the discussion on %s: it no longer has one", page.id)
    return True


# ----------------------------------------------------------------- references


def sync_references(page: Page, markdown: str, comments: list[NotionComment] | None, report: SyncReport) -> bool:
    """Record what the page links to now. Returns whether it settled."""
    if not attachments_config.ENABLED and page_in_scope(page):
        return True
    try:
        if page_in_scope(page):
            diff: ReferenceDiff = sync_page_references(page, markdown, comments)
        else:
            diff = withdraw_page_references(page)
    except Exception as err:
        message = f"{page.id}: could not sync references: {err}"
        log.warning(message)
        report.errors.append(message)
        return False
    report.references_added += diff.added
    report.references_removed += diff.removed
    if diff.added or diff.removed:
        log.info("references on %s: %d added, %d removed, %d kept", page.id, diff.added, diff.removed, diff.kept)
    return True


# ------------------------------------------------------------------- one page


def process_page(
    page: Page,
    client: Source,
    report: SyncReport,
    parent_titles: dict[str, str] | None = None,
    authors: dict[str, str] | None = None,
    *,
    stop: threading.Event | None = None,
) -> bool:
    """Ingest everything on one page. Returns whether the cursor may pass it.

    False only for a transient failure. A page with nothing to index is
    settled: repeating it would produce the same nothing.
    """
    try:
        # Re-read the page: the search result is a summary, and this is the
        # freshest view of a status that may have changed since.
        full = client.get_page(page.id)
    except NotionStopped:
        return False
    except (PageGone, ExportGone) as err:
        # Gone between the listing and now, or never shared. Not evidence of
        # deletion on its own (FR-25): the cleanup confirms that over days.
        log.info("page %s could not be read this pass: %s", page.id, err)
        return True
    except Exception as err:
        report.errors.append(f"{page.id}: {_failure_kind(err)}")
        log.warning("could not read page %s: %s", page.id, _failure_kind(err))
        return False

    report.pages_visited.add(full.id)
    if not isinstance(client, ExportClient) and not page_in_scope(full):
        # Withdraw previously indexed nested/out-of-scope pages even when
        # comment or reference ingestion is now disabled. Do not fetch their
        # body, discussion or parent title just to establish absence.
        documents_settled = prune_removed_documents(full, set(), report)
        comments_settled = _prune_comments(full, report)
        references_settled = sync_references(full, "", None, report)
        return documents_settled and comments_settled and references_settled
    try:
        full = with_parent_title(full, client, parent_titles)
    except NotionStopped:
        return False

    eligible, reason = page_is_eligible(full)

    # Exports contain bodies, not authoritative file/comment/reference lists.
    # Their extraction time is not a live page version either. Keep this a
    # seed operation: add missing bodies, never replace or withdraw live data.
    if isinstance(client, ExportClient):
        if not eligible:
            return True
        report.pages_eligible += 1
        document = page_document(full, client.render_page(full.id).markdown, report=report)
        if document is None:
            return True
        if stop is not None and stop.is_set():
            return False
        try:
            outcome, chunks = ingest_document(document, stop=stop, insert_only=True)
        except EmbeddingStopped:
            return False
        except Exception as err:
            report.errors.append(f"{full.id}: {_failure_kind(err)}")
            report.record(Outcome.FAILED)
            return False
        report.record(outcome)
        report.chunks_written += chunks
        return outcome.is_settled

    # The body is rendered only for an eligible page: it costs one request per
    # level of the block tree, and an unfinished page's text is not indexed.
    rendered: RenderedPage | None = None
    if eligible:
        try:
            rendered = client.render_page(full.id)
        except NotionStopped:
            return False
        except (PageGone, ExportGone) as err:
            log.info("page %s vanished while being read: %s", page.id, err)
            return True
        except Exception as err:
            # A page that could not be read in full is not hashed, not stored
            # and not pruned: nothing about it is decided.
            report.errors.append(f"{page.id}: could not render: {_failure_kind(err)}")
            log.warning("could not render page %s: %s", page.id, _failure_kind(err))
            return False

    # Before the eligibility gate, deliberately, as for ClickUp: a page whose
    # body is too thin or not yet finished can still carry the discussion
    # that explains it, and ingest_comments prunes a thread a page no longer
    # earns.
    try:
        comments, readable = _comments_for_page(full, client, report)
        settled_comments = (
            ingest_comments(full, client, report, comments=comments, authors=authors, stop=stop)
            if readable
            else False
        )
    except NotionStopped:
        return False

    if rendered is not None:
        settled_comments = sync_references(full, rendered.markdown, comments, report) and settled_comments

    if not eligible:
        log.debug("skipping %s: %s", full.id, reason)
        # It may have been eligible last time. Anything it left in the index
        # has to come back out, or the Vault keeps serving a withdrawn page.
        return prune_removed_documents(full, set(), report) and settled_comments

    report.pages_eligible += 1
    assert rendered is not None
    try:
        found = documents_for(full, rendered, client, report)
    except NotionStopped:
        return False
    documents, settled = found.documents, found.settled

    if settled:
        # Only when every document was accounted for: a download that failed
        # says nothing about whether its file still exists (FR-25).
        settled = prune_removed_documents(full, {d.source_path for d in documents} | found.retained, report)

    if not documents:
        if settled:
            log.info("nothing indexable on %s", full.id)
        return settled and settled_comments

    for document in documents:
        if stop is not None and stop.is_set():
            return False
        try:
            outcome, chunks = ingest_document(document, stop=stop)
        except EmbeddingStopped:
            return False
        except Exception as err:
            outcome, chunks = Outcome.FAILED, 0
            report.errors.append(f"{document.source_path}: {err}")
            log.exception("ingest failed for %s", document.source_path)
        report.record(outcome)
        report.chunks_written += chunks
        settled = settled and outcome.is_settled

    return settled and settled_comments


# --------------------------------------------------------------------- sweeps


def recheck_pages(client: Source, report: SyncReport, *, stop: threading.Event | None = None) -> None:
    """Re-read the indexed pages nobody has looked at in longest.

    The window cannot find a new or edited comment, or a link added in one:
    neither moves last_edited_time. Nor can it see a page un-shared or
    trashed. This re-reads whole pages, least-recently-checked first, which
    is what the ClickUp comment and reference sweeps do between them; the
    body's hash makes an unchanged page cost its requests and nothing else.

    Never raises and never touches the cursor. A shutdown ends it between
    pages; whatever it did not reach is first in line next poll.
    """
    if not config.RECHECK_ENABLED:
        return
    limit = config.RECHECK_PER_POLL
    try:
        candidates = _recheck_candidates(report.pages_visited, limit=limit)
    except Exception as err:
        log.warning("could not scan for stale pages: %s", err)
        return

    parent_titles: dict[str, str] = {}
    authors: dict[str, str] = {}
    for page_id in candidates:
        if stop is not None and stop.is_set():
            return
        report.pages_rechecked += 1
        placeholder = Page(id=page_id, title="Untitled", last_edited_ms=0)
        try:
            settled = process_page(placeholder, client, report, parent_titles, authors, stop=stop)
        except NotionStopped:
            return
        if not settled and stop is not None and stop.is_set():
            return
        if settled:
            _mark_page_checked(page_id)


def _recheck_candidates(visited: set[str], *, limit: int) -> list[str]:
    # A page can have only a discussion or references. Apply the limit to
    # distinct pages, after excluding this poll's visits, so neither multiple
    # files nor a repeatedly edited page can starve the rest of the sweep.
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute("""
            WITH known AS (
                SELECT metadata->>'notion_page_id' AS page_id, last_checked AS checked
                FROM ingested_documents
                WHERE origin = 'notion' AND collection = ANY(%s)
                UNION ALL
                SELECT task_id, last_seen FROM task_attachments
                WHERE origin = 'notion' AND removed_at IS NULL
            )
            SELECT page_id FROM known
            WHERE page_id IS NOT NULL AND page_id <> '' AND NOT (page_id = ANY(%s))
            GROUP BY page_id
            ORDER BY CASE WHEN bool_or(checked IS NULL) THEN NULL ELSE min(checked) END
                     NULLS FIRST, page_id
            LIMIT %s
        """, ([config.COLLECTION, config.COMMENT_COLLECTION], list(visited), limit or None))
        return [row[0] for row in cur.fetchall()]


def _mark_page_checked(page_id: str) -> None:
    try:
        with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
            cur.execute("""UPDATE ingested_documents SET last_checked = now()
                WHERE origin = 'notion' AND collection = ANY(%s)
                AND metadata->>'notion_page_id' = %s""",
                ([config.COLLECTION, config.COMMENT_COLLECTION], page_id))
            cur.execute("""UPDATE task_attachments SET last_seen = now()
                WHERE origin = 'notion' AND task_id = %s AND removed_at IS NULL""", (page_id,))
    except Exception as err:
        log.info("could not mark %s as checked: %s", page_id, type(err).__name__)


def _catch_up(client: Source, report: SyncReport, stop: threading.Event | None) -> None:
    if stop is not None and stop.is_set():
        return
    recheck_pages(client, report, stop=stop)


# ------------------------------------------------------------------- one pass


def sync_once(
    client: Source | None = None,
    *,
    since: int | None = None,
    max_ingests: int | None = None,
    stop: threading.Event | None = None,
    cursor_name: str | None = None,
    catch_up: bool = True,
) -> SyncReport:
    """Run a live poll or export import exclusively with respect to cleanup."""
    try:
        with maintenance_lock():
            return _sync_once(client, since=since, max_ingests=max_ingests, stop=stop,
                              cursor_name=cursor_name, catch_up=catch_up)
    except DocumentBusy:
        message = "Notion maintenance already running; sync deferred"
        log.info(message)
        return SyncReport(errors=[message])
    except Exception as err:
        message = f"Notion sync could not run: {_failure_kind(err)}"
        log.warning(message)
        return SyncReport(errors=[message])


def _sync_once(
    client: Source | None = None,
    *,
    since: int | None = None,
    max_ingests: int | None = None,
    stop: threading.Event | None = None,
    cursor_name: str | None = None,
    catch_up: bool = True,
) -> SyncReport:
    """One poll. Never raises; the reasons live in the report.

    `since` overrides the stored cursor for a one-off backfill and never moves
    the cursor backwards or past pages this run never listed, exactly as the
    ClickUp poll's does. `cursor_name` lets the export path keep its own
    watermark.
    """
    max_ingests = config.MAX_INGESTS_PER_POLL if max_ingests is None else max_ingests
    cursor_name = cursor_name or config.CURSOR_NAME
    report = SyncReport()
    owned = client is None

    try:
        if client is None:
            config.require_credentials()
            client = NotionClient(stop=stop)
    except Exception as err:
        report.errors.append(str(err))
        log.error("Notion sync could not start: %s", err)
        return report

    try:
        cursor = inventory.read_cursor(cursor_name)
        report.cursor_before = report.cursor_after = cursor
        start = cursor if since is None else since
        if since is not None:
            log.info("reading pages from %d rather than the cursor %d", start, cursor)

        pages = client.pages_edited_since(start)
        report.pages_seen = len(pages)

        if not pages:
            log.debug("no pages edited since %d", cursor)
            if catch_up:
                _catch_up(client, report, stop)
            return report

        log.info("%d page(s) to consider since %d", len(pages), cursor)

        watermark = cursor
        frozen = False
        ceiling: int | None = None
        parent_titles: dict[str, str] = {}
        authors: dict[str, str] = {}

        for index, page in enumerate(pages):
            if stop is not None and stop.is_set():
                report.deferred = len(pages) - index
                log.info("notion: stopping for shutdown, %d page(s) deferred to the next poll", report.deferred)
                if ceiling is None:
                    ceiling = page.last_edited_ms - 1
                frozen = True
                break

            if max_ingests and report.inserted + report.replaced >= max_ingests:
                report.deferred = len(pages) - index
                log.info("notion: reached the %d-rebuild budget, %d page(s) deferred", max_ingests, report.deferred)
                if ceiling is None:
                    ceiling = page.last_edited_ms - 1
                frozen = True
                break

            settled = process_page(page, client, report, parent_titles, authors, stop=stop)
            if not settled:
                if ceiling is None:
                    ceiling = page.last_edited_ms - 1
                frozen = True
            elif not frozen:
                watermark = max(watermark, page.last_edited_ms)

        if ceiling is not None:
            watermark = min(watermark, ceiling)

        if watermark > cursor and start <= cursor:
            inventory.write_cursor(cursor_name, watermark)
            report.cursor_after = watermark
        elif watermark > cursor:
            log.info(
                "notion: read from %d, after the cursor %d; the cursor was left alone because "
                "this run never listed what lies between them", start, cursor,
            )

        if catch_up:
            _catch_up(client, report, stop)
        log.info("notion sync: %s", report.summary())

    except NotionStopped:
        log.info("notion: poll stopped for shutdown while waiting on Notion")
    except Exception as err:
        report.errors.append(str(err))
        log.exception("notion sync failed")
    finally:
        if owned and client is not None:
            client.close()

    return report


# ------------------------------------------------------------------ the loop


async def _cleanup_if_due(halt: threading.Event | None = None) -> None:
    """Run the cleanup sweep once per day of the weekend window.

    The same schedule and the same reasons as the ClickUp cleanup, remembered
    in the cursor table rather than in a variable because the backend reloads
    on every file save in development.
    """
    if not config.CLEANUP_ON_SCHEDULE or not config.CLEANUP_ENABLED:
        return

    from datetime import datetime

    from refresh import config as refresh_config

    now = datetime.now()
    if not refresh_config.window_is_open(now):
        return

    today = int(now.strftime("%Y%m%d"))
    try:
        if inventory.read_cursor(config.CLEANUP_CURSOR_NAME) >= today:
            return
    except Exception:
        log.exception("could not read the cleanup cursor, skipping this window")
        return

    try:
        from notion.cleanup import sweep

        report = await asyncio.to_thread(sweep, stop=halt)
        log.info("notion cleanup: %s", report.summary())
        for error in report.errors:
            log.warning("notion cleanup: %s", error)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("notion cleanup raised, continuing")
        return

    if ((halt is not None and halt.is_set()) or report.stopped or report.deferred
            or report.failed or report.errors):
        log.info("notion cleanup incomplete; leaving the schedule due for retry")
        return
    try:
        inventory.write_cursor(config.CLEANUP_CURSOR_NAME, today)
    except Exception:
        log.exception("could not record that the cleanup ran")


async def run_forever(stop: asyncio.Event | None = None) -> None:
    """Poll on an interval until asked to stop.

    The pass runs on a worker thread, which a cancel cannot reach, so the
    asyncio stop is mirrored into a threading.Event the pass checks between
    pages and between embedded chunks.
    """
    stop = stop or asyncio.Event()
    interval = max(60, config.POLL_INTERVAL_SECONDS)
    log.info("notion sync started, polling every %ds", interval)

    halt = threading.Event()

    async def mirror() -> None:
        await stop.wait()
        halt.set()

    mirroring = asyncio.create_task(mirror())
    try:
        await _poll_until_stopped(stop, halt, interval)
    finally:
        mirroring.cancel()
    log.info("notion sync stopped")


async def _poll_until_stopped(stop: asyncio.Event, halt: threading.Event, interval: int) -> None:
    while not stop.is_set():
        try:
            report = await asyncio.to_thread(sync_once, stop=halt)
            if report.errors:
                log.warning("notion sync finished with %d error(s); first: %s", len(report.errors), report.errors[0])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("notion sync pass raised, continuing")

        if stop.is_set():
            break
        await _cleanup_if_due(halt)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue


def main() -> None:
    """Run one pass from the command line. See __main__.py for the forms."""
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Sync finished Notion pages.")
    parser.add_argument("--full", action="store_true", help="ignore the cursor and consider every page")
    parser.add_argument("--since", type=int, default=None, help="epoch milliseconds to read from")
    parser.add_argument("--max-ingests", type=int, default=None)
    parser.add_argument("--cleanup", action="store_true", help="remove what Notion no longer has, instead of polling")
    parser.add_argument(
        "--from-export", type=Path, default=None, metavar="DIR",
        help="seed missing page bodies from an export folder; preserve all existing live resources",
    )
    arguments = parser.parse_args()

    if arguments.cleanup:
        from notion.cleanup import sweep

        cleanup_report = sweep()
        print(cleanup_report.summary())
        for error in cleanup_report.errors:
            print(f"  error: {error}")
        return

    since = 0 if arguments.full else arguments.since
    client: Source | None = None
    cursor_name = None
    if arguments.from_export is not None:
        from notion.export import ExportClient

        client = ExportClient(arguments.from_export)
        cursor_name = config.EXPORT_CURSOR_NAME

    report = sync_once(
        client,
        since=since,
        max_ingests=arguments.max_ingests,
        cursor_name=cursor_name,
        # An export is a snapshot: there is nothing to re-check between polls.
        catch_up=client is None,
    )
    print(report.summary())
    for skip in report.file_skips:
        print(f"  skipped: {skip}")
    for error in report.errors:
        print(f"  error: {error}")


if __name__ == "__main__":
    main()
