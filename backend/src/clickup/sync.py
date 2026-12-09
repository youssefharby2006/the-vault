"""Bring closed ClickUp tasks into the Vault, once each, and again when they change.

One pass:

    cursor  ->  finished tasks updated since it, oldest first
                  for each task, for each document it carries:
                      new       -> chunk, embed, insert
                      changed   -> chunk, embed, delete the old rows, insert
                      unchanged -> nothing
                  advance the cursor

The three-way decision is a content hash, not a timestamp. ClickUp's
`date_updated` moves when anybody comments, reassigns or logs time, so a task
closed on Monday reappears in the window all week. The hash is what makes that
cheap: one indexed lookup and the document is done.

Changed means replaced, not merged. The old chunks are deleted inside the same
transaction that inserts the new ones, because a report that got shorter produces
fewer chunks with different ids, and upserting alone would leave the surplus in
the index forever, retrievable and citable, describing a version that no longer
exists.

The cursor is a watermark over contiguous success. A task whose document hit a
transient failure freezes it where it was, so the next poll re-reads that tail.
Later tasks still get processed; they are independent, and re-reading them costs
one hash comparison each. Nothing is ever skipped because of a failure. The
watermark stops strictly below the first task a pass did not settle: the
listing asks for `date_updated` greater than the cursor, and a bulk close
stamps many tasks with the same millisecond, so a cursor written at that
millisecond would hide the failed task from every later poll. Settled tasks
that share it are re-read next poll, at one hash comparison each.

Concurrency is one. Every embed queues on the same Ollama that serves live
answers, and nobody is waiting on this.
"""

from __future__ import annotations

from typing import NamedTuple, Protocol

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import httpx

from clickup import config
from clickup.client import (
    AttachmentGone,
    AttachmentTooLarge,
    ClickUpClient,
    ClickUpError,
    ClickUpStopped,
)
from attachments import config as attachments_config
from attachments import store as reference_store
from attachments import links as attachment_links
from attachments.fetch import CannotOpen, Opener
from attachments.links import link_label
from attachments.model import Reference, ReferenceDiff
from documents.model import ParsedDocument
from clickup.documents import (
    attachment_source_url,
    comment_thread_url,
    google_document,
    google_source_url,
    attachment_document,
    list_is_allowed,
    task_is_in_scope,
    description_document,
    eligible_attachments,
    is_indexed_upload,
    task_is_eligible,
)
from clickup.comments import CommentDocument, comment_document
from clickup.model import Comment, Task, VaultDocument
from clickup.references import facts_for, references_for, sync_task_references
from clickup.readers import UnreadableDocument, to_markdown
from clickup.source import build_client
from ingestion_pipeline import inventory
from ingestion_pipeline.chunk import chunk_file
from ingestion_pipeline.embed import EmbeddingStopped, embed_chunk_file
from ingestion_pipeline.load_comments import delete_comments, write_comments
from ingestion_pipeline.load_rows import delete_rows, write_rows
from ingestion_pipeline.locks import DocumentBusy, document_lock
from ingestion_pipeline.store import store_markdown

log = logging.getLogger(__name__)


class Outcome(Enum):
    """What happened to one document, and whether the cursor may pass it."""

    INSERTED = "inserted"
    REPLACED = "replaced"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"  # permanent: will not succeed on a retry
    FAILED = "failed"  # transient: try again next poll

    @property
    def is_settled(self) -> bool:
        """Whether this outcome lets the watermark move past its task."""
        return self is not Outcome.FAILED


@dataclass
class SyncReport:
    """What one pass did. Returned rather than logged so callers can assert."""

    tasks_seen: int = 0
    tasks_eligible: int = 0
    inserted: int = 0
    replaced: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    removed: int = 0
    chunks_written: int = 0
    # Threads re-read by the sweep rather than because the window turned them up.
    comments_rechecked: int = 0
    # Comments are counted apart from documents. They are checked for every task
    # the poll looks at, including ones whose own text never changed, so folding
    # them into the same totals would make a quiet poll look busy.
    comments_written: int = 0
    comments_unchanged: int = 0
    comments_removed: int = 0
    # References: the files and links a task carries, kept in task_attachments
    # for `/attachment`. Counted apart from documents for the same reason
    # comments are: they are checked on every visit, changed or not.
    references_added: int = 0
    references_removed: int = 0
    # Tasks the reference sweep re-read that neither the window nor the
    # comment sweep had already visited this poll.
    references_rechecked: int = 0
    docs_listed: int = 0
    docs_missing: int = 0
    # Every task this poll re-read in full, so the sweeps do not read one
    # twice. Not a count: a set, because a task can be in the window and in
    # the comment sweep on the same poll.
    tasks_visited: set[str] = field(default_factory=set)
    # Files and threads the poll saw and would not index: an unsupported type,
    # or over a size ceiling. Counted, never silent: an upload somebody
    # expected to be indexed must not vanish without a trace in the report.
    files_skipped: int = 0
    file_skips: list[str] = field(default_factory=list)
    cursor_before: int = 0
    cursor_after: int = 0
    # Tasks that were due and did not get looked at this poll. Never silent:
    # a bound that truncates says so, in the report and in the log.
    deferred: int = 0
    # Whether the source had more finished tasks than one poll may consider.
    truncated: bool = False
    # The gateway was serving the snapshot the last complete poll already
    # read, so this poll did nothing (config.GATEWAY_SKIP_UNCHANGED).
    snapshot_unchanged: bool = False
    errors: list[str] = field(default_factory=list)

    def record(self, outcome: Outcome) -> None:
        setattr(self, outcome.value, getattr(self, outcome.value) + 1)

    def file_skipped(self, reason: str) -> None:
        self.files_skipped += 1
        self.file_skips.append(reason)

    def summary(self) -> str:
        if self.snapshot_unchanged:
            return "gateway unchanged since the last complete poll; nothing to do"
        return (
            f"{self.tasks_eligible}/{self.tasks_seen} task(s) in scope: "
            f"{self.inserted} new, {self.replaced} replaced, "
            f"{self.unchanged} unchanged, {self.skipped} skipped, "
            f"{self.failed} failed, {self.removed} removed "
            f"({self.chunks_written} chunk(s))"
            + (
                f"; comments: {self.comments_written} written, "
                f"{self.comments_unchanged} unchanged, {self.comments_removed} removed"
                + (f", {self.comments_rechecked} rechecked" if self.comments_rechecked else "")
                if (self.comments_written or self.comments_unchanged
                    or self.comments_removed or self.comments_rechecked)
                else ""
            )
            + (
                f"; references: {self.references_added} added, "
                f"{self.references_removed} removed"
                + (f", {self.references_rechecked} tasks rechecked" if self.references_rechecked else "")
                if (self.references_added or self.references_removed or self.references_rechecked)
                else ""
            )
            + (f"; docs: {self.docs_listed} listed" if self.docs_listed else "")
            + (f", {self.docs_missing} missing" if self.docs_missing else "")
            + (f"; files skipped: {self.files_skipped}" if self.files_skipped else "")
            + (f", {self.deferred} deferred to the next poll" if self.deferred else "")
        )


# --------------------------------------------------------------- one document


class PollObserver(Protocol):
    """What a pass tells whoever is watching it. See clickup.progress."""

    def phase(self, name: str) -> None: ...

    def listed(self, tasks: list[Task]) -> None: ...

    def should_skip(self, task: Task) -> bool: ...

    def task_done(self, task: Task, settled: bool | None, report: SyncReport) -> None: ...


def delete_source(dsn: str, collection: str, source_path: str) -> int:
    """Remove one document's chunks from the ClickUp table.

    The name is the one the sync always used, and the one its tests patch;
    only the table behind it moved.
    """
    return delete_rows(
        dsn, table=config.DOCUMENT_TABLE, collection=collection, source_path=source_path,
        source_pipeline=config.ORIGIN,
    )


def _embedded(
    document: VaultDocument | CommentDocument,
    collection: str,
    *,
    stop: threading.Event | None = None,
) -> Path | None:
    """Store, chunk and embed one document. The embedded file, or None.

    None when a stage produced nothing usable, which is a permanent skip:
    chunking or embedding the same bytes again gives the same nothing. Raises
    on a transient failure so the caller can freeze the cursor.
    """
    page_path = store_markdown(
        document.key,
        document.markdown,
        source_url=document.source_url,
        title=document.title,
        origin=config.ORIGIN,
        sensitivity=_sensitivity_of(document),
    )
    if page_path is None:
        return None

    chunk_path = chunk_file(page_path)
    if chunk_path is None:
        log.warning("chunking produced nothing for %s", document.key)
        return None

    embedded_path = embed_chunk_file(
        chunk_path,
        collection=collection,
        title=document.title,
        # The task's own keys reach the chunk rows here. Until this was passed,
        # `_task_scope`'s eleven keys and every `clickup_field_*` stopped at the
        # inventory, so `clickup_task_id` and the custom fields were written but
        # inert: nothing could filter a search by them.
        metadata=document.metadata,
        stop=stop,
    )
    if embedded_path is None:
        # embed_chunk_file swallows the Ollama error and returns None, so this
        # cannot tell "the model is down" from "the file was empty". Treated as
        # transient, because the expensive half is already done and a retry that
        # was not needed costs one hash comparison.
        raise RuntimeError(f"embedding produced nothing for {document.key}")
    return embedded_path


def _record(
    document: VaultDocument | CommentDocument, collection: str, chunk_count: int
) -> None:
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
        sensitivity=_sensitivity_of(document),
        metadata=document.metadata,
    )


def _sensitivity_of(document: VaultDocument | CommentDocument) -> str:
    """The document's own label, so a template or a restricted space's page
    is filed as what it is rather than as the deployment-wide default. The
    metadata key was already set per task; the page and the inventory row
    were still stamped with the default, so the two disagreed."""
    return str((document.metadata or {}).get("clickup_sensitivity") or config.SENSITIVITY)


def _run_stages(document: VaultDocument, *, stop: threading.Event | None = None) -> int:
    """Store, chunk, embed and write one document. Returns chunks written.

    Raises on a transient failure so the caller can freeze the cursor. Returns 0
    when a stage produced nothing usable, which is a permanent skip.
    """
    embedded_path = _embedded(document, config.COLLECTION, stop=stop)
    if embedded_path is None:
        return 0

    # Into the ClickUp table, never document_chunks, and always as a replace:
    # a new document has nothing to delete and a changed one must not keep its
    # previous version's rows beside the new ones.
    return write_rows(
        embedded_path,
        inventory.dsn(),
        table=config.DOCUMENT_TABLE,
        source_pipeline=config.ORIGIN,
        collection=config.COLLECTION,
        source_path=document.source_path,
    )


def _already_current(document: VaultDocument | CommentDocument, state) -> bool:
    """Whether the stored version makes this write pointless or harmful.

    The same text, or text read from an older version of the task than the one
    already stored. A poll that read a task, then spent minutes embedding its
    comments, reached the lock after a faster poll had stored a newer edit and
    replaced it with the older one; the cursor had already passed the task, so
    nothing re-listed it and the stale text stayed. Asked once the lock is
    held, so the answer cannot change before the write.
    """
    if state is None:
        return False
    if state.content_hash == document.content_hash:
        return True
    mine = (document.metadata or {}).get("clickup_date_updated")
    stored = (state.metadata or {}).get("clickup_date_updated")
    return isinstance(mine, int) and isinstance(stored, int) and mine < stored


def ingest_document(
    document: VaultDocument, *, stop: threading.Event | None = None
) -> tuple[Outcome, int]:
    """Decide what this document needs, do it, and record it.

    The inventory row is written only after the chunks commit, so it means "this
    exact text is retrievable" rather than "this document was attempted". A crash
    between the two leaves no row, and the next poll treats the document as new
    and replaces the rows it finds.
    """
    state = inventory.lookup(config.COLLECTION, document.source_path)

    if state is not None and state.content_hash == document.content_hash:
        log.debug("unchanged, skipping: %s", document.source_path)
        return Outcome.UNCHANGED, 0

    replacing = state is not None

    try:
        with document_lock(document.key):
            current = inventory.lookup(config.COLLECTION, document.source_path)
            if _already_current(document, current):
                log.debug("already current, skipping: %s", document.source_path)
                return Outcome.UNCHANGED, 0
            chunk_count = _run_stages(document, stop=stop)
            if chunk_count:
                # Before the lock is released, so the next holder's check
                # above sees this write.
                _record(document, config.COLLECTION, chunk_count)
    except DocumentBusy:
        # Another process holds it, which is no proof it is writing these rows:
        # it may have read an older version of the task, or have died holding
        # the lock, which is only dropped after locks.STALE_SECONDS. So not
        # settled: the cursor stays and the next poll re-reads the task, where
        # the hash comparison makes it cheap once the holder is done. Counted
        # as failed, and not an error: nothing went wrong here.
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


# ------------------------------------------------------------------- one task


def parent_name_for(
    task: Task, client: ClickUpClient, cache: dict[str, str] | None = None
) -> str:
    """The name of this subtask's parent, for the provenance header.

    Cached per poll rather than per process: a cache that outlived the run would
    keep serving a name after somebody renamed the task, and the poller runs for
    weeks. Many subtasks share one parent, so within a poll this is a handful of
    requests rather than one per subtask.

    Never raises. A parent that cannot be read costs the header a nicer label
    and nothing else, and must not fail a task whose own content is fine or
    freeze the cursor behind it.
    """
    if not task.is_subtask:
        return ""

    if cache is not None and task.parent_id in cache:
        return cache[task.parent_id]

    name = ""
    try:
        name = client.get_task(task.parent_id).name
    except Exception as err:
        log.info("could not read parent %s of %s: %s", task.parent_id, task.id, err)

    if cache is not None:
        cache[task.parent_id] = name

    return name


class FoundDocuments(NamedTuple):
    """What one task carries, as far as this pass could read it."""

    documents: list[VaultDocument]
    # Whether every document was accounted for. False only for a transient
    # failure, which freezes the cursor so the task is re-read next poll.
    settled: bool
    # Addresses of documents the task still carries but this pass could not
    # read: a private Google file, an unreadable upload, one over a size
    # ceiling. What was indexed for them before is kept rather than pruned.
    retained: set[str]


_opener: Opener | None = None


def _failure_kind(err: BaseException) -> str:
    """What went wrong, in words that carry no client data (FR-30).

    An httpx error's text is the request URL, which for a download is a signed
    link to the client's file, and other exceptions can quote a file's name.
    The type and the status code are what an operator acts on. The client's
    own errors are kept whole, because it builds them from ids.
    """
    if isinstance(err, ClickUpError):
        return f"{type(err).__name__}: {err}"
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, httpx.HTTPStatusError):
            return f"{type(err).__name__} (HTTP {cause.response.status_code})"
        cause = cause.__cause__ or cause.__context__
    return type(err).__name__


def fetch_reference(reference) -> ParsedDocument:
    """Open a linked Google file for indexing, at its full length.

    The attachment opener already knows how to export a Google file and how
    to tell a private one from a shared one. Its reading ceiling is for
    answers; indexing has its own, applied by the caller.
    """
    global _opener
    if _opener is None:
        _opener = Opener()
    return _opener.open(reference, apply_ceiling=False)


def documents_for(
    task: Task,
    client: ClickUpClient,
    report: SyncReport,
    parent_names: dict[str, str] | None = None,
    *,
    comments: list[Comment] | None = None,
) -> FoundDocuments:
    """Everything on this task worth indexing, and whether anything is worth a retry.

    One attachment failing removes that attachment and leaves the rest of the
    task alone: a report nobody can read should not cost the task's description
    its place in the index.

    `settled` is what stops a transient failure becoming a permanent one. A
    download that has exhausted its own retries is not a document that cannot
    be read, it is one that could not be reached, and if the cursor moves past
    it nothing will ever fetch it again. Which exception arrived is the
    distinction:

        AttachmentGone      the file is off the task. Nothing to retry.
        UnreadableDocument  the bytes will not parse. They will not next time.
        ClickUpStopped      shutting down. Unsettled, and not an error.
        CannotOpen          a linked file that is private, dead or unreadable,
                            unless it says it is transient: an outage.
        anything else       an outage. Freeze the cursor and come back to it.

    `retained` is the other half of correctness: a document the task still
    carries but this pass could not read keeps its last indexed version.
    Removing it would turn "could not read today" into "gone".
    """
    documents: list[VaultDocument] = []
    retained: set[str] = set()
    settled = True
    parent_name = parent_name_for(task, client, parent_names)

    description = description_document(task, parent_name=parent_name, report=report)
    if description is not None:
        documents.append(description)
    elif (
        task.description.strip()
        and len(task.description) >= config.MIN_DESCRIPTION_CHARS
        and config.MAX_DOCUMENT_CHARS
        and len(task.description) > config.MAX_DOCUMENT_CHARS
    ):
        # Skipped for its size, not for being too short to index: what was
        # indexed for it before stays.
        retained.add(task.url)

    eligible = eligible_attachments(task, report)
    # An upload of an indexed type that was not downloaded this pass (over the
    # byte ceiling, or no link in the payload) is still on the task. Its last
    # indexed version stays: a new version over 25 MB used to delete the old
    # one instead of keeping it.
    kept_ids = {attachment.id for attachment in eligible}
    for attachment in task.attachments:
        if is_indexed_upload(attachment) and attachment.id not in kept_ids:
            retained.add(attachment_source_url(task, attachment))

    for attachment in eligible:
        try:
            data = client.download_attachment(task.id, attachment.id)
            markdown = to_markdown(
                data, attachment.extension, filename=attachment.title
            )
        except AttachmentGone as err:
            log.info("attachment vanished before download: %s", err)
            continue
        except AttachmentTooLarge as err:
            # A verdict, like the size check before download: the same file
            # passes the ceiling again next time. Counted and settled, and its
            # last indexed version stays, instead of freezing the cursor on
            # this task for good.
            reason = f"{attachment_source_url(task, attachment)}: {err} (CLICKUP_MAX_ATTACHMENT_BYTES)"
            log.warning("skipping %s", reason)
            report.file_skipped(reason)
            retained.add(attachment_source_url(task, attachment))
            continue
        except UnreadableDocument as err:
            # A verdict, not a failure, so it is counted and not reported as an
            # error: a scanned PDF will never be readable and there is nothing
            # to investigate or retry. The linked-file branch below has always
            # drawn the line here, and this one had it in both lists, which
            # would have alerted on every poll forever the day anything watches
            # `errors`.
            # Identifiers only (FR-30), like every message in this loop.
            reason = f"{attachment_source_url(task, attachment)}: {err}"
            log.warning("cannot read attachment, skipping: %s", reason)
            report.file_skipped(reason)
            retained.add(attachment_source_url(task, attachment))
            continue
        except ClickUpStopped:
            # Waiting on ClickUp when the process began shutting down. The
            # next poll re-reads the task, so nothing more on it is read now.
            return FoundDocuments([], False, retained)
        except Exception as err:
            # Identifiers only (FR-30): an attachment's title is often the
            # client's name, and an HTTP error's text is the signed link.
            message = (
                f"{attachment_source_url(task, attachment)}: download failed: "
                f"{_failure_kind(err)}"
            )
            log.warning(message)
            report.errors.append(message)
            settled = False
            continue

        if config.MAX_DOCUMENT_CHARS and len(markdown) > config.MAX_DOCUMENT_CHARS:
            # Known only after parsing: a small PDF can hold a great deal of
            # text and a large one almost none. Skipped and counted, and
            # settled: the file will be the same size next poll.
            reason = (
                f"{attachment_source_url(task, attachment)}: {len(markdown):,} characters of text is over "
                f"the {config.MAX_DOCUMENT_CHARS:,} character ceiling (CLICKUP_MAX_DOCUMENT_CHARS)"
            )
            log.warning("skipping %s", reason)
            report.file_skipped(reason)
            retained.add(attachment_source_url(task, attachment))
            continue

        documents.append(
            attachment_document(task, attachment, markdown, parent_name=parent_name)
        )

    if config.INGEST_GOOGLE_FILES:
        for reference in references_for(task, comments):
            if reference.provider not in config.GOOGLE_INGEST_PROVIDERS:
                continue
            address = google_source_url(task, reference)
            # The address, never the link's label (FR-30): the label is the
            # name the task gives the file, often the client's.
            label = address
            try:
                parsed = fetch_reference(reference)
            except CannotOpen as err:
                if err.transient:
                    message = f"{label}: could not be fetched now: {err}"
                    log.warning(message)
                    report.errors.append(message)
                    settled = False
                    continue
                reason = f"{label}: {err}"
                log.warning("skipping linked file: %s", reason)
                report.file_skipped(reason)
                retained.add(address)
                continue
            except Exception as err:
                message = f"{label}: fetch failed: {_failure_kind(err)}"
                log.warning(message)
                report.errors.append(message)
                settled = False
                continue

            content = (parsed.content or "").strip()
            if config.MAX_DOCUMENT_CHARS and len(content) > config.MAX_DOCUMENT_CHARS:
                reason = (
                    f"{label}: {len(content):,} characters of text is over the "
                    f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (CLICKUP_MAX_DOCUMENT_CHARS)"
                )
                log.warning("skipping %s", reason)
                report.file_skipped(reason)
                retained.add(address)
                continue

            # What the task calls the link, from wherever it was pasted, so the
            # doc can be found by that name and not only through the text
            # that names it.
            if reference.found_in == "comment":
                source_text = next(
                    (c.text for c in comments or [] if c.id == reference.comment_id), ""
                )
            else:
                source_text = task.description
            link_name = link_label(source_text, reference.url)

            documents.append(
                google_document(
                    task, reference, content, parent_name=parent_name, label=link_name
                )
            )

    return FoundDocuments(documents, settled, retained)


def prune_removed_documents(
    task: Task, expected: set[str], report: SyncReport
) -> bool:
    """Remove what this task used to produce and no longer does.

    The half of "updates are removed and re-ingested" that is easy to miss. The
    replace path covers a document whose text changed. This covers a document
    that stopped existing: an attachment deleted, or a description cut down below
    the threshold that made the task worth indexing at all.

    Without it, that task stops being eligible, nothing looks at it again, and
    its old chunks stay in the index, retrievable and citable, describing work
    that was withdrawn. Which is exactly the failure the connector exists to
    prevent, arriving through the back door.

    This is not inferring deletion from a failure (FR-25). The task was read
    successfully and genuinely no longer carries the document. A read that failed
    never reaches here.

    Returns whether the check completed. A database that cannot be reached is not
    grounds for taking the whole poll down with it: this task is unsettled, the
    cursor stays put, and the next run tries again. Letting the exception through
    aborted every remaining task in the batch, which is how CI found it.
    """
    try:
        indexed = inventory.documents_by_metadata(
            config.COLLECTION, "clickup_task_id", task.id
        )
    except Exception as err:
        message = f"could not check {task.id} for removed documents: {err}"
        log.warning(message)
        report.errors.append(message)
        return False

    stale = [state for state in indexed if state.source_path not in expected]

    if not stale:
        return True

    ceiling = config.MAX_REMOVALS_PER_POLL
    if ceiling and report.removed + len(stale) > ceiling:
        # A ceiling rather than a rate: one poll emptying the corpus is a config
        # mistake, and the right response is to stop and be seen, not to proceed
        # carefully.
        message = (
            f"refusing to remove {len(stale)} more document(s) for {task.id}: "
            f"past the {ceiling} per-poll ceiling. "
            "Check CLICKUP_ALLOWED_LIST_IDS and CLICKUP_MIN_DESCRIPTION_CHARS."
        )
        log.error(message)
        report.errors.append(message)
        # Not settled: the documents are still there and still wrong, and a
        # later poll under a corrected config should get another go at them.
        return False

    for state in stale:
        try:
            delete_source(inventory.dsn(), config.COLLECTION, state.source_path)
            inventory.forget(config.COLLECTION, state.source_path)
        except Exception as err:
            message = f"could not remove {state.source_path}: {err}"
            log.warning(message)
            report.errors.append(message)
            continue

        report.removed += 1
        log.info(
            "removed %s: the task no longer produces it", state.source_path
        )

    return True


def _run_comment_stages(
    document: CommentDocument, *, stop: threading.Event | None = None
) -> int:
    """Store, chunk, embed and write one task's discussion. Returns chunks written.

    The same stages a document goes through. Only the write differs, because
    these rows belong in `task_comments`.
    """
    embedded_path = _embedded(document, config.COMMENT_COLLECTION, stop=stop)
    if embedded_path is None:
        return 0

    return write_comments(
        embedded_path,
        inventory.dsn(),
        collection=config.COMMENT_COLLECTION,
        source_path=document.source_path,
    )


def ingest_comments(
    task: Task,
    client: ClickUpClient,
    report: SyncReport,
    parent_names: dict[str, str] | None = None,
    *,
    comments: list[Comment] | None,
    stop: threading.Event | None = None,
) -> bool:
    """Bring this task's discussion up to date. Returns whether it settled.

    `comments` is the thread the caller already read, because the reference
    diff wants the same links and one fetch serves both. It is None only when
    nothing wants comments or the list is out of scope, and both of those
    return below before it is used.

    Runs for every task the poll looks at, before and regardless of whether the
    task itself is eligible as a document. Two reasons.

    A task can be commented on for weeks while its description never moves. Its
    content hash would match every time, so anything hanging off the document
    decision would never look at the thread again.

    And the thinnest tasks are often the ones whose knowledge is entirely in the
    comments. `task_is_eligible` turns those away, correctly, because their
    description is not a document; their discussion still is.

    The thread has its own identity and its own hash, so it gets the same
    new/changed/unchanged treatment as everything else, and an unchanged thread
    costs one indexed lookup.
    """
    if not config.COMMENTS_ENABLED:
        return True

    # The list allowlist scopes comments too. `task_is_eligible` checks it, but
    # this runs before that gate on purpose, so without repeating the check here
    # turning comments on would quietly index the discussion on every list in
    # the workspace, including the admin and time-tracking ones the allowlist
    # exists to keep out.
    #
    # Only that half of the gate is repeated. A description too thin to be a
    # document is exactly the case where the thread is the knowledge, and that
    # must still be read.
    #
    # Out of scope removes as well as skips. A finished task moved to a list
    # outside the allowlist, or on a list blocked after it was indexed, had its
    # documents pruned and its discussion left answerable indefinitely. The
    # task was read successfully, so this is not deletion inferred from a
    # failure (FR-25).
    if not task_is_in_scope(task):
        return _prune_comments(task, report)

    # The other half of the gate that does apply. Only finished work enters the
    # index, and a discussion is a document like any other: a task moved back
    # to `blocked` or `to start` is work in progress, and its thread must not
    # stay answerable any more than its description does.
    #
    # This ran before the eligibility check and wrote the thread regardless, so
    # a task that left a finished status had its description pruned and its
    # discussion re-indexed on the same pass, header and all, reading
    # `Status: blocked`. Found on a task whose one attachment was deleted and
    # which was then blocked: no documents left, so nothing pruned it, and the
    # thread outlived the status that justified indexing it.
    if not task.is_indexable:
        return _prune_comments(task, report)

    document = comment_document(
        task, comments, parent_name=parent_name_for(task, client, parent_names)
    )

    if document is None:
        # Nothing worth keeping now. If there was before, it has to go: a thread
        # that was deleted or trimmed below the floor must not stay answerable.
        return _prune_comments(task, report)

    if config.MAX_DOCUMENT_CHARS and len(document.markdown) > config.MAX_DOCUMENT_CHARS:
        # A thread past the ceiling is left as it was last indexed: old is
        # better than gone for a discussion, and the report says so.
        reason = (
            f"{task.id}/comments: {len(document.markdown):,} characters is over the "
            f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (CLICKUP_MAX_DOCUMENT_CHARS)"
        )
        log.warning("skipping %s", reason)
        report.file_skipped(reason)
        return True

    try:
        state = inventory.lookup(config.COMMENT_COLLECTION, document.source_path)
    except Exception as err:
        # Unsettled rather than raised, like the prune: one database blip must
        # not end the poll for every task after this one, or the sweeps.
        report.errors.append(f"{task.id}: comment inventory: {err}")
        log.warning("could not look up the thread on %s: %s", task.id, err)
        return False
    if state is not None and state.content_hash == document.content_hash:
        report.comments_unchanged += 1
        return True

    try:
        # Locked like a document. The thread was written with no lock at all,
        # so two polls wrote it at once, and one that read an older thread
        # could replace a newer one.
        with document_lock(document.key):
            current = inventory.lookup(config.COMMENT_COLLECTION, document.source_path)
            if _already_current(document, current):
                report.comments_unchanged += 1
                return True
            chunk_count = _run_comment_stages(document, stop=stop)
            if chunk_count:
                try:
                    _record(document, config.COMMENT_COLLECTION, chunk_count)
                except Exception as err:
                    # The rows are written and unrecorded, which the next pass
                    # reads as a changed thread and replaces: the same as the
                    # documents path.
                    report.errors.append(f"{task.id}: comment inventory: {err}")
                    log.warning("could not record the thread on %s: %s", task.id, err)
                    return False
    except DocumentBusy:
        # Not settled: the next poll re-reads it, cheaply once the holder is done.
        log.info("locked elsewhere, retrying next poll: %s", document.key)
        return False
    except EmbeddingStopped:
        # Shutting down, not failing: unsettled, so the next poll redoes it.
        return False
    except Exception as err:
        message = f"{document.source_path}: {err}"
        report.errors.append(message)
        log.exception("comment ingest failed for %s", document.source_path)
        return False

    if chunk_count == 0:
        log.warning("comments produced no chunks: %s", document.source_path)
        return True

    report.comments_written += 1
    report.chunks_written += chunk_count
    log.info(
        "indexed %d comment(s) on %s (%d chunks)",
        document.comment_count,
        task.id,
        chunk_count,
    )
    return True


def _read_comments(
    task: Task, client: ClickUpClient, report: SyncReport
) -> list[Comment] | None:
    """The task's thread, or None when it could not be read.

    None, not an empty list: a thread that could not be fetched says nothing
    about whether it is empty, and everything downstream treats the two
    differently.
    """
    try:
        return client.comments_for(task.id)
    except Exception as err:
        message = f"{task.id}: could not read comments: {err}"
        log.warning(message)
        report.errors.append(message)
        return None


def _comments_for_task(
    task: Task, client: ClickUpClient, report: SyncReport
) -> tuple[list[Comment] | None, bool]:
    """Read the thread once for everything that wants it.

    Returns (comments, readable). `readable` is False only when a fetch was
    needed and failed; a task nothing wants comments for is (None, True).
    """
    wanted = config.COMMENTS_ENABLED or attachments_config.ENABLED
    if not wanted or not task_is_in_scope(task):
        return None, True

    comments = _read_comments(task, client, report)
    return comments, comments is not None


def withdraw_task_references(task: Task) -> ReferenceDiff:
    """Mark every live reference on a task that has left scope as removed."""
    return reference_store.sync_task(facts_for(task), [], comments_seen=True)


def sync_references(
    task: Task, comments: list[Comment] | None, report: SyncReport
) -> bool:
    """Record what the task carries now. Returns whether it settled.

    Runs for every task the poll visits, eligible as a document or not, in the
    same scope as comments: a task can gain or lose an attachment without its
    description moving, and the thinnest task can still carry the sheet that
    answers the question.

    `comments` None means the thread could not be read this pass; the diff
    then leaves comment-found links alone rather than marking them removed.
    """
    if not attachments_config.ENABLED:
        return True

    try:
        if task_is_in_scope(task):
            diff = sync_task_references(task, comments)
        else:
            # Out of scope now, however it got in. Its references are marked
            # removed, as its documents and thread are pruned, rather than
            # left openable through `/attachment`. They come back if it does.
            diff = withdraw_task_references(task)
    except Exception as err:
        message = f"{task.id}: could not sync references: {err}"
        log.warning(message)
        report.errors.append(message)
        return False

    report.references_added += diff.added
    report.references_removed += diff.removed
    if diff.added or diff.removed:
        log.info(
            "references on %s: %d added, %d removed, %d kept",
            task.id,
            diff.added,
            diff.removed,
            diff.kept,
        )
    return True


def _prune_comments(task: Task, report: SyncReport) -> bool:
    """Remove a discussion this task no longer has."""
    source_path = comment_thread_url(task)

    try:
        state = inventory.lookup(config.COMMENT_COLLECTION, source_path)
    except Exception as err:
        report.errors.append(f"{task.id}: could not check for stale comments: {err}")
        return False

    if state is None:
        return True

    try:
        delete_comments(inventory.dsn(), config.COMMENT_COLLECTION, source_path)
        inventory.forget(config.COMMENT_COLLECTION, source_path)
    except Exception as err:
        report.errors.append(f"{source_path}: could not remove comments: {err}")
        return False

    report.comments_removed += 1
    log.info("removed the discussion on %s: it no longer has one", task.id)
    return True


def recheck_comment_threads(
    client: ClickUpClient, report: SyncReport, *, stop: threading.Event | None = None
) -> None:
    """Re-read the threads nobody has looked at in longest.

    The poll window cannot find an edited or deleted comment. Posting one moves
    the task's `date_updated`; editing or deleting one does not, which was
    checked against the live API rather than assumed. So a comment corrected
    after the fact, or withdrawn, would stay answerable indefinitely unless
    something else happened to that task.

    Bounded and least-recently-checked first, so the cost per poll is fixed and
    an interrupted run resumes rather than restarting at the same head.

    Never raises and never touches the cursor. This is catch-up work running
    beside the window pass, and a failure here must not hold back tasks the
    window found and handled correctly. A shutdown ends it between threads;
    whatever it did not reach is still first in line next poll.
    """
    if not config.COMMENTS_ENABLED or not config.COMMENT_RECHECK_ENABLED:
        return
    limit = config.COMMENT_RECHECK_PER_POLL

    try:
        # 0 is every indexed thread, not none.
        stale = inventory.least_recently_checked(
            config.COMMENT_COLLECTION, limit=limit if limit > 0 else None
        )
    except Exception as err:
        log.warning("could not scan for stale threads: %s", err)
        return

    for state in stale:
        if stop is not None and stop.is_set():
            return
        task_id = state.metadata.get("clickup_task_id")
        if not task_id:
            # Nothing to re-fetch it with. Marked anyway so it does not sit at
            # the head of the queue forever, blocking the threads behind it.
            _mark_checked(state)
            continue

        try:
            task = client.get_task(str(task_id))
        except ClickUpStopped:
            return
        except Exception as err:
            # A task that cannot be read says nothing about whether it still
            # exists (FR-25). Left alone, and left unmarked so it is retried.
            log.info("could not re-read task %s for its comments: %s", task_id, err)
            continue

        report.comments_rechecked += 1
        report.tasks_visited.add(task.id)
        comments, readable = _comments_for_task(task, client, report)
        if not readable:
            # Left unmarked so it is retried, like a task that could not be
            # read at all.
            continue
        settled = ingest_comments(task, client, report, comments=comments, stop=stop)
        if not settled and stop is not None and stop.is_set():
            # Stopped mid-embed: left unmarked, so it is first in line next poll.
            return
        sync_references(task, comments, report)
        _mark_checked(state)


def recheck_linked_files(
    client: ClickUpClient, report: SyncReport, *, stop: threading.Event | None = None
) -> None:
    """Re-read tasks whose linked Google files are indexed, oldest-checked first.

    A Google file is fetched when its task is polled, and the poll only sees a
    task that changed in ClickUp. Editing the file in Google changes nothing in
    ClickUp, so the index kept serving the old text until somebody touched the
    task. Re-syncing the task re-fetches the file; the content hash decides
    whether anything is written, so an unchanged file costs one export request.

    Never raises and never touches the cursor, like the other re-checks.
    """
    if not config.INGEST_GOOGLE_FILES:
        return

    try:
        states = inventory.least_recently_checked(config.COLLECTION, limit=None)
    except Exception as err:
        log.warning("could not scan for linked files: %s", err)
        return

    for state in states:
        if stop is not None and stop.is_set():
            return
        metadata = state.metadata or {}
        if metadata.get("document_kind") != "linked-google-file":
            continue
        task_id = str(metadata.get("clickup_task_id") or "")
        if not task_id or task_id in report.tasks_visited:
            continue

        try:
            task = client.get_task(task_id)
        except ClickUpStopped:
            return
        except Exception as err:
            # A task that cannot be read says nothing about its files (FR-25).
            # Left unmarked, so it is the first one tried next time.
            log.info("could not re-read task %s for its linked files: %s", task_id, err)
            continue

        report.tasks_visited.add(task.id)
        process_task(task, client, report, stop=stop)
        try:
            inventory.mark_checked(config.COLLECTION, state.source_path)
        except Exception as err:
            log.info("could not mark %s as checked: %s", state.source_path, err)


def recheck_references(
    client: ClickUpClient, report: SyncReport, *, stop: threading.Event | None = None
) -> None:
    """Re-read every task the reference table knows that this poll has not.

    The comment sweep already re-reads every task with an indexed thread, and
    the reference diff rides along on that. This covers the rest: a task whose
    attachments are its only content, or one whose comments are switched off.
    Removing an attachment does not move `date_updated` any more than editing
    a comment does, so without this a removed file would stay openable.

    Never raises and never touches the cursor. A shutdown ends it between
    tasks.
    """
    if not attachments_config.ENABLED:
        return

    try:
        known = reference_store.task_ids_known(origin="clickup")
    except Exception as err:
        log.warning("could not list tasks with references: %s", err)
        return

    for task_id in known:
        if stop is not None and stop.is_set():
            return
        if task_id in report.tasks_visited:
            continue

        try:
            task = client.get_task(task_id)
        except ClickUpStopped:
            return
        except Exception as err:
            # A task that cannot be read says nothing about its attachments
            # (FR-25). Its rows stay as they are.
            log.info("could not re-read task %s for its references: %s", task_id, err)
            continue

        report.tasks_visited.add(task.id)
        report.references_rechecked += 1
        # None when the thread could not be read, which is what the diff
        # wants: comment-found links are then left alone.
        comments, _ = _comments_for_task(task, client, report)
        sync_references(task, comments, report)


# ClickUp's parent types for a Doc (4 space, 5 folder, 12 workspace are the
# others). A Doc whose parent is a task belongs to that task.
_DOC_PARENT_TASK = 1
_DOC_PARENT_LIST = 6


def sync_workspace_docs(
    client: ClickUpClient, report: SyncReport, *, stop: threading.Event | None = None
) -> None:
    """Record every Doc no task links to, so `/attachment` opens it by its link.

    Never indexed, by ruling: a Doc is read live when asked. Listed every
    poll. A Doc a task links is already that task's reference, with its task
    id and link, and gets no row here. A Doc a complete listing no longer
    holds counts a miss and is deleted after three consecutive misses
    spanning at least 72 hours, the rule the cleanup applies to deleted tasks
    (FR-25); one that comes back starts again from nothing. A listing that
    fails counts nothing.

    Never raises and never touches the cursor.
    """
    if not (attachments_config.ENABLED and config.DOCS_ENABLED):
        return
    if stop is not None and stop.is_set():
        return

    try:
        docs = client.list_docs()
    except ClickUpStopped:
        return
    except Exception as err:
        log.warning("could not list ClickUp Docs, leaving their references as they are: %s",
                    _failure_kind(err))
        return

    references = [_doc_reference(doc) for doc in docs if _doc_list_allowed(doc)]
    report.docs_listed = len(references)
    try:
        diff, missing = reference_store.sync_workspace_docs(references, listed=bool(docs))
    except Exception as err:
        report.errors.append(f"could not record ClickUp Docs: {_failure_kind(err)}")
        return
    report.references_added += diff.added
    _remove_confirmed_docs(missing, live=diff.added + diff.kept + len(missing), report=report)


def _remove_confirmed_docs(missing, *, live: int, report: SyncReport) -> None:
    """Delete the Doc rows confirmed gone, under the cleanup's own rule and ceiling."""
    from clickup.cleanup import _ready_to_remove as ready_to_remove

    report.docs_missing = len(missing)
    ready = [item.reference_id for item in missing if ready_to_remove(item.misses, item.first_missing)]
    if not ready:
        return
    if not config.CLEANUP_ENABLED:
        log.info("%d ClickUp Doc(s) confirmed gone and kept: removal is off "
                 "(CLICKUP_CLEANUP_ENABLED)", len(ready))
        return

    ceiling = config.MAX_DELETE_FRACTION
    if ceiling and len(ready) > max(1, int(live * ceiling)):
        # A listing that loses most of the workspace after a bad deploy must
        # not be able to empty the table. Stop and be seen.
        message = (
            f"refusing to remove {len(ready)} of {live} ClickUp Doc(s): past the "
            f"{ceiling:.0%} ceiling (CLICKUP_MAX_DELETE_FRACTION). Nothing was removed."
        )
        log.error(message)
        report.errors.append(message)
        return

    try:
        deleted = reference_store.delete_workspace_docs(ready)
    except Exception as err:
        report.errors.append(f"could not remove confirmed-gone ClickUp Docs: {_failure_kind(err)}")
        return
    report.references_removed += len(deleted)
    # Ids, not names (FR-30): a Doc's name is often the client's.
    log.info("removed %d ClickUp Doc(s) confirmed gone: %s", len(deleted), ", ".join(deleted))


def _doc_list_allowed(doc: dict) -> bool:
    """A Doc in a list the poll does not read is left out, like that list's tasks.

    One in a folder, a space or the workspace is in no list, so it is in.
    """
    parent = doc.get("parent") or {}
    if parent.get("type") == _DOC_PARENT_LIST and parent.get("id"):
        return list_is_allowed(str(parent["id"]))
    return True


def _doc_reference(doc: dict) -> Reference:
    doc_id = str(doc["id"])
    parent = doc.get("parent") or {}
    parent_type = parent.get("type")
    parent_id = str(parent.get("id") or "")
    on_task = parent_type == _DOC_PARENT_TASK and bool(parent_id)
    workspace = str(doc.get("workspace_id") or config.TEAM_ID)

    return Reference(
        reference_id=f"doc:{doc_id}",
        task_id=parent_id if on_task else "",
        task_url=f"https://app.clickup.com/t/{parent_id}" if on_task else "",
        task_name="",
        list_id=parent_id if parent_type == _DOC_PARENT_LIST else "",
        list_name="",
        kind="link",
        provider="clickup_doc",
        title=str(doc.get("name") or "").strip() or "ClickUp Doc",
        url=attachment_links.doc_url(workspace, doc_id),
        found_in="workspace",
    )


def _catch_up(
    client: ClickUpClient, report: SyncReport, stop: threading.Event | None
) -> None:
    """The sweeps for changes the poll window cannot see. Not while shutting down.

    One place, so an idle poll and a busy one cannot drift apart: returning
    early on an idle poll once meant the sweep only ran when there was work.
    """
    if stop is not None and stop.is_set():
        return
    recheck_comment_threads(client, report, stop=stop)
    recheck_linked_files(client, report, stop=stop)
    recheck_references(client, report, stop=stop)
    sync_workspace_docs(client, report, stop=stop)


def _gateway_snapshot(client) -> int | None:
    """The snapshot the source is serving, when it is one that has them.

    Only the gateway does; ClickUp's own API is live and has no marker, so
    it answers None and every poll there runs as it always has.
    """
    if not config.GATEWAY_SKIP_UNCHANGED:
        return None
    read = getattr(client, "snapshot_marker", None)
    if not callable(read):
        return None
    try:
        return read()
    except Exception as err:  # noqa: BLE001 - unknown means poll in full
        log.info("clickup: could not read the gateway snapshot: %s", err)
        return None


def _last_complete_snapshot() -> int | None:
    try:
        return inventory.read_cursor(config.GATEWAY_SNAPSHOT_CURSOR) or None
    except Exception as err:
        log.info("clickup: could not read the last complete snapshot: %s", err)
        return None


def _remember_snapshot(
    snapshot: int | None,
    report: SyncReport,
    *,
    frozen: bool,
    stop: threading.Event | None,
) -> None:
    """Record the snapshot as read in full, only when this poll really did.

    Not after an error, a frozen cursor, a truncated listing, deferred work or
    a shutdown: each of those leaves something unread, and remembering the
    snapshot would stop every later poll from reading it until the next
    refresh. Not remembering costs one more full poll.
    """
    if snapshot is None:
        return
    if frozen or report.errors or report.truncated or report.deferred:
        return
    if stop is not None and stop.is_set():
        return
    try:
        inventory.write_cursor(config.GATEWAY_SNAPSHOT_CURSOR, snapshot)
    except Exception as err:
        log.info("clickup: could not record snapshot %d as read: %s", snapshot, err)


def _mark_checked(state) -> None:
    try:
        inventory.mark_checked(config.COMMENT_COLLECTION, state.source_path)
    except Exception as err:
        log.info("could not mark %s as checked: %s", state.source_path, err)


def process_task(
    task: Task,
    client: ClickUpClient,
    report: SyncReport,
    parent_names: dict[str, str] | None = None,
    *,
    stop: threading.Event | None = None,
) -> bool:
    """Ingest everything on one task. Returns whether the cursor may pass it.

    False only for a transient failure. A task with nothing to index, or one
    whose attachment is permanently unreadable, is settled: repeating it would
    produce the same nothing.
    """
    try:
        # Re-read the task in full. The workspace-wide list endpoint returns a
        # summary without attachments, and this is also the freshest view of a
        # description that may have changed since the page was fetched.
        full = client.get_task(task.id)
    except ClickUpStopped:
        # Shutting down while waiting on ClickUp. Unsettled, not an error.
        return False
    except Exception as err:
        report.errors.append(f"{task.id}: {err}")
        log.warning("could not read task %s: %s", task.id, err)
        return False

    report.tasks_visited.add(full.id)

    # Before the eligibility gate, deliberately. A task whose description is too
    # thin to be a document can still carry the discussion that explains it, and
    # a task whose description never changes can be commented on for weeks.
    # The thread is read once and serves both the comment index and the
    # reference diff, which wants the links people pasted into it.
    comments, readable = _comments_for_task(full, client, report)
    settled_comments = (
        ingest_comments(full, client, report, parent_names, comments=comments, stop=stop)
        if readable
        else False
    )
    settled_comments = sync_references(full, comments, report) and settled_comments

    eligible, reason = task_is_eligible(full)
    if not eligible:
        log.debug("skipping %s: %s", full.id, reason)
        # It may have been eligible last time. Anything it left in the index has
        # to come back out, or the Vault keeps serving a withdrawn document.
        return prune_removed_documents(full, set(), report) and settled_comments

    report.tasks_eligible += 1
    found = documents_for(full, client, report, parent_names, comments=comments)
    documents, settled = found.documents, found.settled

    if settled and readable:
        # Only when every document was accounted for. A download that failed
        # says nothing about whether its attachment still exists, and pruning on
        # an incomplete picture would delete a document that is merely
        # unreachable right now. A thread that could not be read is the same
        # gap: it hides the Google files linked from it, and pruning then would
        # delete documents the task still carries (FR-25). The task is already
        # unsettled for its comments, so the next poll prunes on a full view.
        settled = prune_removed_documents(
            full, {document.source_path for document in documents} | found.retained, report
        )

    if not documents:
        if settled:
            log.info("nothing indexable on %s", full.id)
        return settled and settled_comments

    for document in documents:
        try:
            outcome, chunks = ingest_document(document, stop=stop)
        except EmbeddingStopped:
            # Shutting down mid-document. Nothing was written for it, and the
            # task is unsettled, so the cursor stops here and the next poll
            # re-reads it. Not an error: nothing went wrong.
            return False
        except Exception as err:
            # Transient by default. Anything that reaches here is an outage or a
            # bug, and both are better retried than silently dropped.
            outcome, chunks = Outcome.FAILED, 0
            message = f"{document.source_path}: {err}"
            report.errors.append(message)
            log.exception("ingest failed for %s", document.source_path)

        report.record(outcome)
        report.chunks_written += chunks
        settled = settled and outcome.is_settled

    return settled and settled_comments


# ------------------------------------------------------------------- one pass


def _still_indexed(task: Task) -> bool:
    """Whether the index still holds anything this task produced.

    The listing keeps only finished tasks. A task that has left a finished
    status is not finished work any more, and what it produced has to leave
    the index with it; without this it would never be looked at again and
    its report would stay retrievable and citable. Asked only for unfinished
    tasks the window found, so it costs a query or two per reopened task. On a
    database that cannot answer, the task is kept: the prune then fails
    visibly and freezes the cursor, rather than the task being dropped in
    silence.

    Both collections, not just the documents. A task whose attachments were
    all deleted keeps its comment thread, and asking only about documents
    answered "nothing here" for it, so the listing never admitted it again and
    the thread outlived the finished status that justified indexing it. Found
    on a task moved to `blocked` after its one attachment was removed: zero
    documents, one thread, and no poll would ever look at it again.
    """
    for collection in (config.COLLECTION, config.COMMENT_COLLECTION):
        try:
            if inventory.documents_by_metadata(collection, "clickup_task_id", task.id):
                return True
        except Exception as err:
            log.warning("could not check whether %s is still indexed: %s", task.id, err)
            return True
    return False


def sync_once(
    client: ClickUpClient | None = None,
    *,
    since: int | None = None,
    max_tasks: int | None = None,
    max_ingests: int | None = None,
    stop: threading.Event | None = None,
    observer: "PollObserver | None" = None,
) -> SyncReport:
    """One poll. Never raises; the reasons live in the report.

    `observer`, when given, is told the task list once it is known, may skip a
    task it already settled, and hears about each task as it settles. Only the
    `--full` command line passes one (clickup.progress.FullIngest); the poller
    inside the API does not, so its behaviour is unchanged.

    Every finished task updated since the cursor is looked at, and by default
    every changed document is rebuilt in the same poll. `max_tasks` and
    `max_ingests` bound those when set; 0 is unbounded. Reaching the ingest bound
    freezes the cursor so the remainder is re-read rather than skipped.

    `since` overrides the stored cursor for a one-off backfill. It does not move
    the cursor backwards: the watermark only ever advances, so a run from 0
    leaves the cursor where it already was or ahead of it. Nor does it move the
    cursor forwards past tasks it never listed: a `since` later than the cursor
    processes its window and leaves the cursor where it was, so the gap is
    still read by the next normal poll. Moving the cursor on purpose is done by
    seeding sync_cursors (see the README).

    Safe to call concurrently with itself only in the sense that the per-document
    locks stop two runs writing the same files. Two pollers is still a
    misconfiguration, not a design.
    """
    max_tasks = config.MAX_TASKS_PER_POLL if max_tasks is None else max_tasks
    max_ingests = config.MAX_INGESTS_PER_POLL if max_ingests is None else max_ingests
    report = SyncReport()
    owned = client is None

    try:
        config.require_credentials()
        if client is None:
            # One switch, one place: `clickup.source`. Both clients expose the
            # same surface, so everything below this line is the same for
            # either source.
            client = build_client(stop=stop)
    except Exception as err:
        report.errors.append(str(err))
        log.error("ClickUp sync could not start: %s", err)
        return report

    try:
        cursor = inventory.read_cursor(config.CURSOR_NAME)
        report.cursor_before = cursor
        report.cursor_after = cursor

        start = cursor if since is None else since
        if since is not None:
            log.info("reading finished tasks from %d rather than the cursor %d", start, cursor)

        # The gateway's nightly snapshot: when it is the one the last complete
        # poll read, there is nothing new anywhere in it. Routine polls only;
        # a --full run or a --since backfill always reads.
        snapshot = _gateway_snapshot(client) if since is None and observer is None else None
        if snapshot is not None and snapshot == _last_complete_snapshot():
            report.snapshot_unchanged = True
            log.info("clickup: gateway snapshot %d already read in full; nothing to do", snapshot)
            return report

        if observer is not None:
            observer.phase("Listing tasks from the source (a few minutes on the gateway)...")
        tasks = client.finished_tasks_since(start, limit=max_tasks, keep=_still_indexed)
        report.tasks_seen = len(tasks)
        if observer is not None:
            observer.listed(tasks)

        # Counted past `start` only: the gateway also returns up to a day of
        # overlap behind the cursor, which the cap does not apply to, and
        # counting it would call a complete listing truncated.
        if max_tasks and sum(1 for t in tasks if t.date_updated > start) >= max_tasks:
            # Said out loud rather than inferred from a suspiciously round
            # number. A poll that stopped looking is not a poll that found
            # nothing more.
            report.truncated = True
            log.warning(
                "clickup: hit the %d-task ceiling for one poll; the rest are read "
                "next poll. Raise CLICKUP_MAX_TASKS_PER_POLL if this recurs.",
                max_tasks,
            )

        if not tasks:
            log.debug("no finished tasks since %d", cursor)
            # Not a return. The re-check sweep exists for the changes this
            # window cannot see, and an idle workspace is exactly when it has
            # room to run: returning here meant it only ever ran on the polls
            # that already had work.
            _catch_up(client, report, stop)
            _remember_snapshot(snapshot, report, frozen=False, stop=stop)
            return report

        log.info("%d task(s) to consider since %d", len(tasks), cursor)

        watermark = cursor
        frozen = False
        # Strictly below the first task this pass did not settle. See the
        # module docstring: a cursor at its millisecond would hide it for good.
        ceiling: int | None = None
        # One poll's worth of parent names. See parent_name_for.
        parent_names: dict[str, str] = {}

        for index, task in enumerate(tasks):
            if stop is not None and stop.is_set():
                # Shutting down. The same as reaching the budget: freeze, and
                # the next poll re-reads what this one did not reach.
                report.deferred = len(tasks) - index
                log.info(
                    "clickup: stopping for shutdown, %d task(s) deferred to the next poll",
                    report.deferred,
                )
                if ceiling is None:
                    ceiling = task.date_updated - 1
                frozen = True
                break

            if max_ingests and report.inserted + report.replaced >= max_ingests:
                # The expensive half is spent. Stop, freeze, and say how much is
                # left: the watermark must not advance past work nobody did.
                report.deferred = len(tasks) - index
                log.info(
                    "clickup: reached the %d-rebuild budget for this poll, "
                    "%d task(s) deferred to the next one",
                    max_ingests,
                    report.deferred,
                )
                if ceiling is None:
                    ceiling = task.date_updated - 1
                frozen = True
                break

            if observer is not None and observer.should_skip(task):
                # Settled by an earlier run of this same ingest at this same
                # version: nothing to read. Settled for the watermark too.
                if not frozen:
                    watermark = max(watermark, task.date_updated)
                observer.task_done(task, None, report)
                continue

            settled = process_task(task, client, report, parent_names, stop=stop)
            if observer is not None:
                observer.task_done(task, settled, report)

            if not settled:
                # Stop the watermark here, keep working. The tail gets re-read
                # next poll, where everything already indexed costs one hash
                # comparison and nothing else.
                if ceiling is None:
                    ceiling = task.date_updated - 1
                frozen = True
            elif not frozen:
                watermark = max(watermark, task.date_updated)

        if ceiling is not None:
            watermark = min(watermark, ceiling)

        if report.truncated and tasks[-1].date_updated - 1 > start:
            # The listing stopped at max_tasks, as likely as not inside one
            # millisecond. A cursor at the last task's millisecond would pass
            # the tasks cut off there for good (the listing asks for strictly
            # later), so it stays below it and they are listed again.
            watermark = min(watermark, tasks[-1].date_updated - 1)

        if watermark > cursor and start <= cursor:
            inventory.write_cursor(config.CURSOR_NAME, watermark)
            report.cursor_after = watermark
        elif watermark > cursor:
            log.info(
                "clickup: read from %d, after the cursor %d; the cursor was left "
                "alone because this run never listed what lies between them",
                start,
                cursor,
            )

        # After the cursor, deliberately. This is catch-up work for the changes
        # the window structurally cannot see, and it must never hold back a
        # watermark the window pass has already earned. Not while shutting
        # down: it is catch-up, and it catches up next poll.
        if observer is not None:
            observer.phase("Re-checking indexed threads, linked files and references...")
        _catch_up(client, report, stop)
        _remember_snapshot(snapshot, report, frozen=frozen, stop=stop)

        log.info("clickup sync: %s", report.summary())

    except ClickUpStopped:
        # Shutting down while waiting on ClickUp, most often out a 429. The
        # cursor was not moved past anything unfinished; the next poll resumes.
        log.info("clickup: poll stopped for shutdown while waiting on ClickUp")
    except Exception as err:
        report.errors.append(str(err))
        log.exception("clickup sync failed")
    finally:
        if owned and client is not None:
            client.close()

    return report


# ------------------------------------------------------------------ the loop


async def _cleanup_if_due(halt: threading.Event | None = None) -> None:
    """Run the cleanup sweep once per day of the weekend window.

    In the refresh's window rather than on a cadence of its own, because it
    costs a request per known task and that work should not compete with a
    consultant on a client call. Once per day of it, remembered in the cursor
    table rather than in a variable: this process reloads whenever a file is
    saved, and an in-memory counter would mean the sweep never ran in
    development and ran unpredictably in production.

    `halt` reaches the sweep on its worker thread, which a cancel cannot. A
    sweep it stopped does not mark the day swept, so the next process runs it.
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
        from clickup.cleanup import sweep

        report = await asyncio.to_thread(sweep, stop=halt)
        log.info("clickup cleanup: %s", report.summary())
        for error in report.errors:
            log.warning("clickup cleanup: %s", error)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("clickup cleanup raised, continuing")
        return

    if (halt is not None and halt.is_set()) or getattr(report, "stopped", False):
        log.info("clickup cleanup stopped for shutdown; it resumes on the next start")
        return

    # Only after it finished. A sweep that died halfway should be tried again
    # in this window rather than written off until next weekend.
    try:
        inventory.write_cursor(config.CLEANUP_CURSOR_NAME, today)
    except Exception:
        log.exception("could not record that the cleanup ran")


async def run_forever(stop: asyncio.Event | None = None) -> None:
    """Poll on an interval until asked to stop.

    The pass itself is blocking, so it runs on a worker thread rather than on the
    event loop serving requests. A failed pass is logged and the loop continues:
    a sync that stops on the first outage needs a human to notice, and this one
    catches up on its own.
    """
    stop = stop or asyncio.Event()
    interval = max(60, config.POLL_INTERVAL_SECONDS)

    log.info("clickup sync started, polling every %ds", interval)

    # The poll runs on a worker thread, which neither a cancel nor the asyncio
    # stop can reach. It checks this between tasks and between chunks, so a
    # reload does not wait out the shutdown grace period mid-poll.
    halt = threading.Event()

    async def mirror() -> None:
        await stop.wait()
        halt.set()

    mirroring = asyncio.create_task(mirror())
    try:
        await _poll_until_stopped(stop, halt, interval)
    finally:
        mirroring.cancel()

    log.info("clickup sync stopped")


async def _poll_until_stopped(
    stop: asyncio.Event, halt: threading.Event, interval: int
) -> None:
    while not stop.is_set():
        try:
            report = await asyncio.to_thread(sync_once, stop=halt)
            if report.errors:
                log.warning(
                    "clickup sync finished with %d error(s); first: %s",
                    len(report.errors),
                    report.errors[0],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("clickup sync pass raised, continuing")

        if stop.is_set():
            break

        await _cleanup_if_due(halt)

        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue


def main() -> None:
    """Run one pass from the command line.

        python -m clickup.sync                      # one normal poll
        python -m clickup.sync --full               # every finished task, not
                                                    # only those since the cursor
        python -m clickup.sync --full --max-ingests 100

    `--full` is what reaches tasks that finished before the cursor was first
    written. The incremental path asks for `date_updated > cursor` and can never
    see them, so they stay unindexed however many polls run.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Sync finished ClickUp tasks.")
    parser.add_argument(
        "--full",
        action="store_true",
        help=(
            "ignore the cursor and consider every finished task; shows progress "
            "and resumes an interrupted full run from its checkpoint"
        ),
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="with --full: discard the checkpoint and start the full run over",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="print how far the current or last full run got, and exit",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="with --full: plain logs instead of the progress bar",
    )
    parser.add_argument(
        "--since",
        type=int,
        default=None,
        help="epoch milliseconds to read from, instead of the stored cursor",
    )
    parser.add_argument("--max-tasks", type=int, default=None)
    parser.add_argument("--max-ingests", type=int, default=None)
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help=(
            "check every task the index holds and remove what ClickUp no longer "
            "has, instead of polling"
        ),
    )
    arguments = parser.parse_args()

    from clickup import progress

    checkpoint_path = checkpoint_file()

    if arguments.status:
        print(progress.status_text(progress.Checkpoint.load(checkpoint_path)))
        return

    if arguments.full and not arguments.no_progress:
        _run_full_with_progress(arguments, checkpoint_path)
        return

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    if arguments.cleanup:
        from clickup.cleanup import sweep

        cleanup_report = sweep()
        print(cleanup_report.summary())
        for error in cleanup_report.errors:
            print(f"  error: {error}")
        return

    since = 0 if arguments.full else arguments.since

    report = sync_once(
        since=since,
        max_tasks=arguments.max_tasks,
        max_ingests=arguments.max_ingests,
    )
    print(report.summary())
    for error in report.errors:
        print(f"  error: {error}")


def checkpoint_file() -> Path:
    """Where a full run keeps its checkpoint (config.CHECKPOINT_FILE)."""
    if config.CHECKPOINT_FILE:
        return Path(config.CHECKPOINT_FILE)
    from ingestion_pipeline import document as layout

    return layout.LEDGER_DIR / "clickup-full-ingest.json"


def _run_full_with_progress(arguments, checkpoint_path: Path) -> None:
    """A `--full` pass with a progress bar, a checkpoint and a clean Ctrl-C.

    Logs go to a file beside the checkpoint rather than the terminal, because
    one INFO line per gateway request would scroll the bar away; warnings and
    errors still reach the terminal. The first Ctrl-C asks the pass to stop
    after the document in hand, which the pipeline already supports; the
    second one kills it, and even then the checkpoint holds every task
    settled so far and the database write in flight is atomic.
    """
    import signal
    import sys

    from clickup import progress

    log_path = checkpoint_path.with_suffix(".log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    to_file = logging.FileHandler(log_path, encoding="utf-8")
    to_file.setLevel(logging.INFO)
    to_file.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    bar = progress.ProgressBar(sys.stderr)
    # Warnings on a line of their own above the bar, not run on from it.
    to_terminal = progress.BarLogHandler(bar, logging.WARNING)
    to_terminal.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [to_file, to_terminal]

    existing = None if arguments.restart else progress.Checkpoint.load(checkpoint_path)
    if existing is not None and existing.finished:
        # A finished ingest is not resumed: a new --full is a new pass, and
        # everything in it is hash-compared, so nothing unchanged is rewritten.
        existing = None
    checkpoint = existing or progress.Checkpoint(path=checkpoint_path)

    observer = progress.FullIngest(checkpoint, bar)
    bar.message(f"Full ClickUp ingest. Checkpoint: {checkpoint_path}")
    bar.message(f"Detailed log: {log_path}")
    if existing is not None:
        bar.message(
            f"Resuming the ingest started {existing.started_at} "
            f"({len(existing.done):,} task(s) already settled)."
        )

    stop = threading.Event()

    def interrupt(_signum, _frame):
        if stop.is_set():
            raise KeyboardInterrupt
        stop.set()
        bar.message(
            "Stopping after the current document. Run the same command to "
            "resume. Ctrl-C again to stop immediately."
        )

    previous = signal.signal(signal.SIGINT, interrupt)
    report = SyncReport()
    try:
        report = sync_once(
            since=0,
            max_tasks=arguments.max_tasks,
            max_ingests=arguments.max_ingests,
            stop=stop,
            observer=observer,
        )
    finally:
        signal.signal(signal.SIGINT, previous)
        # Truncated counts as stopped: a --max-tasks listing that settled all
        # of its tasks has still not seen the rest of the source.
        stopped = stop.is_set() or bool(report.deferred) or report.truncated
        observer.finish(stopped=stopped)

    print(report.summary())
    for error in report.errors[:20]:
        print(f"  error: {error}")
    if len(report.errors) > 20:
        print(f"  ... and {len(report.errors) - 20} more, in {log_path}")
    if checkpoint.finished:
        print("Full ingest complete.")
    else:
        print(
            "Not finished: "
            + ("stopped. " if stop.is_set() else "")
            + (f"{observer.unsettled} task(s) failed and will be retried. " if observer.unsettled else "")
            + "Run the same command to continue where it left off."
        )


if __name__ == "__main__":
    main()
