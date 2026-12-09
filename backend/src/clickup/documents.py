"""Decide what on a task is a document, and build it.

A closed task is not automatically knowledge. Most of what closes in a
consultancy workspace is time-tracking and admin: "Meetings & Communication",
"Project Administration", "Billing & Reporting", repeated across every client
list, closing every week, carrying nothing. Indexed, they arrive in retrieval as
a wall of near-identical chunks competing with real answers for the same top-k
slots, and they are expensive to remove once embedded.

So eligibility is decided in two places. The list allowlist keeps whole
categories of task out. The content check keeps the empty ones out of the lists
that survive.

Every document gets a context header before its body. A chunk retrieved six
months later arrives with no surroundings, and "which client, which project,
which task" is exactly what a consultant needs to judge whether it applies.
"""

from __future__ import annotations

import logging
from typing import Protocol

from attachments import config as attachments_config
from attachments import links
from clickup import config, fields as custom_fields, native
from documents import reader as document_reader
from clickup.model import Attachment, Task, VaultDocument, slugify

log = logging.getLogger(__name__)


def list_is_allowed(list_id: str, list_name: str = "") -> bool:
    """Whether a list is in scope, by id and, when known, by name.

    The name rule is what keeps every client's `Admin` list out without an id
    per client (see config.BLOCKED_LIST_NAMES). A caller with only an id, a
    Doc's parent list for instance, is judged on the id alone.
    """
    if list_id in config.BLOCKED_LIST_IDS:
        return False
    if list_name and list_name.strip().lower() in config.BLOCKED_LIST_NAMES:
        return False
    if config.ALLOWED_LIST_IDS:
        return list_id in config.ALLOWED_LIST_IDS
    return True


def task_is_in_scope(task: Task) -> bool:
    """Whether anything on this task may be read: documents, thread, references.

    The list rules plus the space block. Kept apart from `list_is_allowed`
    because that one is handed a bare list id (a ClickUp Doc's parent, for
    instance) and has no space to check, while everything hanging off a task
    must honour both.

    Every caller that scopes by list scopes by this instead, because a space
    forbidden for holding HR or billing data is forbidden for its comment
    threads and its attachment references too, not only for its descriptions.
    """
    # getattr rather than attribute access: a task that reached here without a
    # space is judged on its list instead of raising. The gateway sends `space`
    # as an id-only object and could omit it, and model.py parses every other
    # field with a default for the same reason.
    space_id = getattr(task, "space_id", "")
    if space_id and space_id in config.BLOCKED_SPACE_IDS:
        return False
    return list_is_allowed(task.list_id, getattr(task, "list_name", ""))


def task_is_eligible(task: Task) -> tuple[bool, str]:
    """Whether this task can produce documents, and why not when it cannot."""
    if task.archived:
        return False, "archived"

    if not task.is_indexable:
        return False, f"status {task.status!r} is type {task.status_type!r}, not closed"

    if task.space_id and task.space_id in config.BLOCKED_SPACE_IDS:
        return False, f"space {task.space_id} is blocked"

    if not list_is_allowed(task.list_id, task.list_name):
        return False, f"list {task.list_name or task.list_id} is not in scope"

    if any(is_indexed_upload(attachment) for attachment in task.attachments):
        return True, ""

    if _has_description(task):
        return True, ""

    return (
        False,
        f"no supported attachment and a {len(task.description)}-character description",
    )


def _has_description(task: Task) -> bool:
    """Whether the task's description is long enough to be indexed on its own."""
    return bool(task.description.strip()) and len(task.description) >= config.MIN_DESCRIPTION_CHARS


def provenance_lines(task: Task, parent_name: str = "") -> list[str]:
    """Project, folder and parent: the header lines every ClickUp page shares."""
    lines: list[str] = []
    if task.list_name:
        lines.append(f"Project: {task.list_name}")
    if task.folder_name:
        lines.append(f"Folder: {task.folder_name}")

    if task.is_subtask:
        label = parent_name or task.parent_id
        lines.append(f"Parent: {label} (https://app.clickup.com/t/{task.parent_id})")
    return lines


def _context_header(
    task: Task, *, attachment: Attachment | None = None, parent_name: str = ""
) -> str:
    """Provenance, in the indexed text itself.

    In the text rather than only in metadata because retrieval scores against
    content and the generated tsvector, and because the model answering the
    question sees the chunk, not the row.

    That last point is why the parent belongs here. Roughly half the indexed
    ClickUp documents are subtasks, and without this a question about one
    feature returns three sibling chunks with nothing saying they describe parts
    of the same piece of work. `clickup_parent_id` was already on the inventory
    row, where neither retrieval nor the model can reach it.

    The parent's name rather than only its id, because `86caxqxvv` matches no
    question anybody asks. The id is the fallback for when it cannot be
    resolved: a relationship recorded badly still beats one not recorded.
    """
    lines = [f"# {task.name}", ""]

    if attachment is not None:
        lines.append(f"Attachment: {attachment.title}")

    lines += provenance_lines(task, parent_name)

    lines.append(f"Status: {task.status}")

    # The structured half of the task: which client, who owns it, what kind of
    # work. Indexed here rather than only in metadata because retrieval scores
    # against the content, and these are the terms a client-context question
    # actually uses. Measured at a median of four lines and 8% of the page.
    lines += custom_fields.header_lines(task.custom_fields)

    # The native half: who did it, how long it took, when. The guide's quick
    # reference answers "who built it" from assignees and "how long" from
    # time_spent, and neither was anywhere in the index.
    lines += native.header_lines(task)

    lines.append(f"Source: {task.url}")
    lines.append("")

    return "\n".join(lines)


def task_document_key(task: Task, suffix: str) -> str:
    """A readable, unique, filesystem-safe name for one document.

    This becomes the markdown filename, and parser.py turns that filename into
    `source_name` on every chunk, which is part of the generated tsvector. Words
    first so keyword search and citations have something to work with, then the
    task id so two tasks with the same name stay apart.
    """
    return f"clickup_{slugify(task.name)}_{task.id}_{suffix}"


def sensitivity_for(task: Task) -> str:
    """What this document is: delivered client work, boilerplate, or restricted.

    A template retrieves and cites exactly like a real engagement once it is
    chunked, so without this key a gameplan can be quoted back as evidence of
    what was built for somebody. A restricted space (Scitecs Operations, the
    private one) is delivered work that the guide says to handle with care,
    and the label is what a future permission filter reads. `getattr` for the
    same reason the space block uses it: a task that reached here without a
    space is judged as ordinary work rather than raising.
    """
    space_id = getattr(task, "space_id", "")
    if space_id in config.TEMPLATE_SPACE_IDS:
        return config.BOILERPLATE_SENSITIVITY
    if space_id in config.RESTRICTED_SPACE_IDS:
        return config.RESTRICTED_SENSITIVITY
    return config.SENSITIVITY


_sensitivity = sensitivity_for


def _task_scope(task: Task, parent_name: str) -> dict:
    """The task-level keys every ClickUp document carries, in one order."""
    return {
        "clickup_list_id": task.list_id,
        "clickup_list_name": task.list_name,
        "clickup_folder": task.folder_name,
        "clickup_space_id": task.space_id,
        "clickup_status": task.status,
        "clickup_is_subtask": task.is_subtask,
        "clickup_parent_id": task.parent_id,
        "clickup_parent_name": parent_name,
        # Which version of the task this was read from. The poll compares it
        # under the lock, so an older read never replaces a newer write.
        "clickup_date_updated": task.date_updated,
        # What this document is, so a reader can tell delivered client work
        # from a template. The ingestion guide asks for Templates "clearly
        # labelled as boilerplate rather than as delivered work", and without
        # a key saying so the two are indistinguishable once chunked: a
        # gameplan and a real engagement retrieve alike and cite alike.
        "clickup_sensitivity": sensitivity_for(task),
        **custom_fields.metadata(task.custom_fields),
        **native.metadata(task),
    }


# A description is the request, not the record (ingestion guide, section 3):
# it is almost never updated to say what happened. Said in the page itself so
# the model does not read "build the workflow" as evidence that it was built.
BRIEF_NOTE = (
    "Note: this is the request as written. What was delivered is in the "
    "task's discussion, where there is one."
)


def description_document(
    task: Task, *, parent_name: str = "", report: SkipSink | None = None
) -> VaultDocument | None:
    """The task's own description, when there is enough of it to be worth it."""
    if not _has_description(task):
        return None
    if config.MAX_DOCUMENT_CHARS and len(task.description) > config.MAX_DOCUMENT_CHARS:
        reason = (
            f"{task.id}/description: {len(task.description):,} characters is over the "
            f"{config.MAX_DOCUMENT_CHARS:,} character ceiling (CLICKUP_MAX_DOCUMENT_CHARS)"
        )
        log.warning("skipping %s", reason)
        if report is not None:
            report.file_skipped(reason)
        return None

    checklists = native.checklist_section(task)
    body = task.description.rstrip()
    if checklists:
        body = f"{body}\n\n{checklists}"

    return VaultDocument(
        key=task_document_key(task, "description"),
        source_url=task.url,
        title=task.name,
        markdown=_context_header(task, parent_name=parent_name) + BRIEF_NOTE + "\n\n" + body,
        task_id=task.id,
        kind="description",
        metadata={
            "clickup_task_id": task.id,
            **_task_scope(task, parent_name),
            "document_kind": "task-description",
        },
    )


def attachment_document(
    task: Task, attachment: Attachment, markdown: str, *, parent_name: str = ""
) -> VaultDocument:
    """One parsed attachment, ready to store.

    The identity carries the attachment id, so replacing one report on a task
    leaves the others alone. The citation URL carries it as a query parameter,
    which ClickUp ignores while still opening the task, so the identity is unique
    and the link still works.
    """
    return VaultDocument(
        key=task_document_key(task, f"attachment-{attachment.id}"),
        source_url=attachment_source_url(task, attachment),
        title=attachment.title or task.name,
        markdown=_context_header(
            task, attachment=attachment, parent_name=parent_name
        )
        + markdown,
        task_id=task.id,
        kind="attachment",
        metadata={
            "clickup_task_id": task.id,
            "clickup_attachment_id": attachment.id,
            "clickup_attachment_name": attachment.title,
            **_task_scope(task, parent_name),
            "document_kind": "task-attachment",
            "file_extension": attachment.extension,
        },
    )


def attachment_source_url(task: Task, attachment: Attachment) -> str:
    """The identity of one upload: the task's link plus the attachment id."""
    return f"{task.url}?attachment={attachment.id}"


def comment_thread_url(task: Task) -> str:
    """The identity of a task's comment thread: one spelling, for the writer and the pruner."""
    return f"{task.url}?comments=1"


def _google_identifier(reference) -> str:
    return links.google_id(reference.url) or reference.reference_id


def google_source_url(task: Task, reference) -> str:
    """The identity of one linked Google file, scoped to the task like an upload.

    Per task rather than per file, so a file linked from two tasks is two
    documents that are pruned and cited with their own task, the same way an
    upload is. ClickUp ignores the parameter and still opens the task.
    """
    return f"{task.url}?google={_google_identifier(reference)}"


def google_document(
    task: Task, reference, markdown: str, *, parent_name: str = "", label: str = ""
) -> VaultDocument:
    """One linked Google file the poll fetched, ready to store.

    The file's own link is in the text and in the metadata, so a consultant can
    get from a citation to the file in one step even though the citation opens
    the task.

    `label` is what the task calls the link ("Shared reference doc"). It goes
    into the header and the title, because it is how people ask for the file,
    and without it the only text naming the file was the description.
    """
    linked = f"{label} ({reference.url})" if label else reference.url
    return VaultDocument(
        key=task_document_key(task, f"google-{_google_identifier(reference)}"),
        source_url=google_source_url(task, reference),
        title=label or reference.title or "Google file",
        markdown=_context_header(task, parent_name=parent_name)
        + f"Linked file: {linked}\n\n"
        + markdown,
        task_id=task.id,
        kind="google",
        metadata={
            "clickup_task_id": task.id,
            **_task_scope(task, parent_name),
            "document_kind": "linked-google-file",
            "google_url": reference.url,
            "google_provider": reference.provider,
            "found_in": reference.found_in,
        },
    )


def is_indexed_upload(attachment: Attachment) -> bool:
    """Whether the poll indexes this upload's text into the corpus."""
    return _extension_of(attachment) in config.SUPPORTED_EXTENSIONS


def is_referenced_upload(attachment: Attachment) -> bool:
    """Whether the poll records this upload in the reference table instead.

    Only when `/attachment` could actually open it, which `documents.reader`
    answers because it is the reader that would be asked. A format nothing can
    turn into text is not referenced: the row would refuse every time, which is
    noise in a table whose whole purpose is "open this and answer from it"
    (ruled 2026-09-08). The file is still on the task in ClickUp, and the poll
    report counts it so it is not lost silently.

    Kept apart from `is_indexed_upload` and read by `references.references_for`
    as well, so one upload cannot be claimed by both destinations.
    """
    if is_indexed_upload(attachment):
        return False
    return document_reader.handles(_extension_of(attachment))


def _extension_of(attachment: Attachment) -> str:
    return (attachment.extension or "").lstrip(".").lower()


class SkipSink(Protocol):
    """Where a skipped file is counted, so the poll report says it happened."""

    def file_skipped(self, reason: str) -> None: ...


def eligible_attachments(
    task: Task, report: SkipSink | None = None
) -> list[Attachment]:
    """The attachments worth downloading, with every real skip logged and counted.

    Counted as well as logged: an upload somebody expected to be indexed must
    not vanish without a trace.

    A type this poll does not index is not one of those. Since the 2026-09-08
    ruling it goes to the reference table instead and `/attachment` opens it,
    so it is logged at info and left out of the count: a task with three
    screenshots is working as designed, and a report that called them skipped
    would bury the over-size and unreadable files that are real losses. With
    references turned off there is no second destination, and then it is a
    loss and is counted.
    """
    keep: list[Attachment] = []

    def skip(reason: str, *, level: int = logging.WARNING) -> None:
        log.log(level, "skipping %s", reason)
        if report is not None:
            report.file_skipped(reason)

    for attachment in task.attachments:
        # Identifiers only (FR-30): a file's title is often the client's name.
        where = attachment_source_url(task, attachment)
        if not is_indexed_upload(attachment):
            kind = f".{attachment.extension or '?'}"
            referenced = is_referenced_upload(attachment)
            if referenced and attachments_config.ENABLED:
                log.info(
                    "referencing rather than indexing %s: %s is not an indexed type "
                    "(CLICKUP_SUPPORTED_EXTENSIONS); open it with /attachment",
                    where,
                    kind,
                )
            elif referenced:
                skip(
                    f"{where}: {kind} would be referenced but "
                    "references are off (ATTACHMENTS_ENABLED), so nothing holds it",
                    level=logging.INFO,
                )
            else:
                skip(
                    f"{where}: nothing can read a {kind}, so it is "
                    "neither indexed nor referenced; it stays on the task in ClickUp",
                    level=logging.INFO,
                )
            continue

        if config.MAX_ATTACHMENT_BYTES and attachment.size > config.MAX_ATTACHMENT_BYTES:
            skip(
                f"{where}: {attachment.size:,} bytes is over the "
                f"{config.MAX_ATTACHMENT_BYTES:,} byte ceiling (CLICKUP_MAX_ATTACHMENT_BYTES)"
            )
            continue

        if not attachment.url:
            skip(f"{where}: no download url in the payload")
            continue

        keep.append(attachment)

    return keep
