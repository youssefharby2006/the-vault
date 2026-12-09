"""What a ClickUp task links to outside ClickUp, as references.

External documents only. A file uploaded to ClickUp is the poll's business:
it is downloaded, parsed and indexed, and a question finds it in the corpus
like anything else. What the corpus cannot hold is what lives elsewhere, the
Google Sheet in the brief, the Loom and the Figma in the thread, the web page
somebody linked, and those are what this records, from all three places a
link can sit, with each row remembering where it came from.
"""

from __future__ import annotations

import logging

import httpx

from attachments import links
from attachments import store as reference_store
from attachments.model import (
    PROVIDER_LABELS,
    Reference,
    ReferenceDiff,
    TaskFacts,
    TaskNotFound,
    TaskOutOfScope,
)
from clickup.documents import (
    attachment_source_url,
    is_referenced_upload,
    task_is_in_scope,
)
from clickup.model import Attachment, Comment, Task

log = logging.getLogger(__name__)

# Not references. A ClickUp-hosted file is an upload the poll ingests (or, when
# the parser cannot read it, an upload nothing can use); a link to another
# ClickUp task, list or view is navigation, not a document. A ClickUp Doc is a
# document (`clickup_doc`) and is recorded like any other link.
EXCLUDED_PROVIDERS = frozenset({"clickup", "clickup_app"})


def facts_for(task: Task) -> TaskFacts:
    return TaskFacts(
        task_id=task.id,
        task_url=task.url,
        task_name=task.name,
        list_id=task.list_id,
        list_name=task.list_name,
    )


def _from_attachment(task: Task, attachment: Attachment) -> Reference:
    if attachment.url:
        provider, kind = links.classify(attachment.url)
        url = links.normalize_url(attachment.url)
    else:
        # No download link in the payload. The task URL plus the id is still a
        # unique, working address: ClickUp ignores the parameter and opens the
        # task, and the id is what the download endpoint needs.
        provider, kind = "clickup", "file"
        url = attachment_source_url(task, attachment)

    return Reference(
        reference_id=attachment.id,
        task_id=task.id,
        task_url=task.url,
        task_name=task.name,
        list_id=task.list_id,
        list_name=task.list_name,
        kind=kind,
        provider=provider,
        title=attachment.title,
        url=url,
        extension=attachment.extension,
        mimetype=attachment.mimetype,
        size_bytes=attachment.size,
        found_in="attachments",
    )


def _title_for_link(url: str, provider: str) -> str:
    if provider == "web":
        host = url.split("/", 3)[2] if "//" in url else url
        return f"Web page ({host})"
    return PROVIDER_LABELS.get(provider, "Link")


def _from_link(task: Task, url: str, found_in: str, comment_id: str = "") -> Reference:
    provider, kind = links.classify(url)
    title = _title_for_link(url, provider)

    return Reference(
        reference_id=links.link_reference_id(task.id, url),
        task_id=task.id,
        task_url=task.url,
        task_name=task.name,
        list_id=task.list_id,
        list_name=task.list_name,
        kind=kind,
        provider=provider,
        title=title,
        url=url,
        found_in=found_in,
        comment_id=comment_id,
    )


def references_for(task: Task, comments: list[Comment] | None) -> list[Reference]:
    """Every link on this task, and every upload the poll does not index, each once.

    An upload of an indexed type (PDF, Word, TXT) is left out: its text is in
    the corpus already, and a reference would be a second route to the same
    words. An upload nothing can read is left out too: the row would refuse
    every time it was asked. What is left is the middle, a spreadsheet or an
    export that `/attachment` opens and answers from (ruled 2026-09-08).
    ClickUp's attachment list is also read for files linked into it from
    outside, a Drive file added through the picker.

    A link is judged differently. A Loom or a Figma cannot be read either, and
    is still recorded, because the reference is the only record that the
    recording or the diagram exists (ADR-003). An upload needs no such record:
    it is on the task in ClickUp, where anyone can see it.

    A pasted link to a ClickUp-hosted file is an upload, listed or not, and is
    left to the attachment list, which knows its type. A link that appears in
    both the description and a comment is recorded where it was seen first.
    """
    found: dict[str, Reference] = {}

    for attachment in task.attachments:
        reference = _from_attachment(task, attachment)
        if reference.is_clickup_file:
            if not is_referenced_upload(attachment):
                continue
        elif reference.provider in EXCLUDED_PROVIDERS:
            continue
        found[reference.url] = reference

    def add_links(text: str, found_in: str, comment_id: str = "") -> None:
        for url in links.extract_urls(text):
            if url in found:
                continue
            provider, _ = links.classify(url)
            if provider in EXCLUDED_PROVIDERS:
                continue
            found[url] = _from_link(task, url, found_in, comment_id)

    add_links(task.description, "description")

    for comment in comments or []:
        add_links(comment.text, "comment", comment.id)

    return list(found.values())


def sync_task_references(
    task: Task, comments: list[Comment] | None
) -> ReferenceDiff:
    """Record what the task carries now. `comments` None means not read."""
    return reference_store.sync_task(
        facts_for(task),
        references_for(task, comments),
        comments_seen=comments is not None,
    )


def refresh_task(task_id: str, client) -> TaskFacts:
    """Re-read one task live and bring its references up to date.

    What `/attachment` does when somebody names a task, so a file added an hour
    ago is on the list even though the poll has not run yet. Two requests.

    Raises TaskNotFound when ClickUp says there is no such task for this
    token (404, or 403 for a task in a workspace it cannot see) and
    TaskOutOfScope when its list or its space is one the connector does not
    read. A 401 is the token being refused, which says nothing about the task;
    it propagates like any other outage so the caller falls back to what the
    table holds rather than telling the person their task does not exist.
    """
    try:
        task = client.get_task(task_id)
    except httpx.HTTPStatusError as err:
        if err.response.status_code in (403, 404):
            raise TaskNotFound(task_id) from err
        raise

    # `task_is_in_scope`, not `list_is_allowed`: a space blocked for holding HR
    # or billing data is blocked for its references too, and this path reads a
    # task live rather than one the poll already admitted.
    if not task_is_in_scope(task):
        raise TaskOutOfScope(task.list_name or task.list_id)

    comments: list[Comment] | None
    try:
        comments = client.comments_for(task.id)
    except Exception as err:
        log.info("could not read comments on %s during refresh: %s", task.id, err)
        comments = None

    sync_task_references(task, comments)
    return facts_for(task)
