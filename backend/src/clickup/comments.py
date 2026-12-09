"""A task's comments, as one document for the comments table.

Comments are treated as one document per task rather than one per comment, for
two reasons.

A single comment is rarely the answer. "Client said Thursday works" means nothing
without the two comments either side of it, and retrieving one orphaned line
gives the model a fragment it cannot use. Keeping the thread together lets the
chunker split it where the text actually breaks, the same way it splits a
document.

And it costs no new machinery. One markdown file per task goes through
`store_markdown`, `chunk_file` and `embed_chunk_file` unchanged, exactly as a
description does. Only the final insert differs, because these rows land in
`task_comments`.

The trade is that adding one comment re-chunks and re-embeds that task's whole
thread. That is not free: a sample of 29 real submission threads had a median of
6,000 characters and a longest of 44,000, so a busy task pays a full rebuild for
each new remark. It is accepted because the alternative, one document per
comment, retrieves fragments nobody can use, and because a thread only grows
while its task is open.

Automated comments are dropped before any of this. See
config.IGNORED_COMMENT_AUTHORS.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from clickup import config, native, quality
from clickup.documents import (
    comment_thread_url,
    provenance_lines,
    sensitivity_for,
    task_document_key,
)
from clickup.model import Comment, Task

log = logging.getLogger(__name__)


def _when(posted_at: int) -> str:
    if not posted_at:
        return ""
    try:
        return datetime.fromtimestamp(posted_at / 1000, timezone.utc).strftime(
            "%Y-%m-%d"
        )
    except (ValueError, OSError, OverflowError):
        return ""


@dataclass(frozen=True)
class CommentDocument:
    """One task's comment thread, ready to store.

    Deliberately the same shape as VaultDocument. The sync path treats them
    alike, and the only thing that differs downstream is which table the rows
    are written to.
    """

    key: str
    source_url: str
    title: str
    markdown: str
    task_id: str
    comment_count: int
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def source_path(self) -> str:
        return self.source_url

    @property
    def content_hash(self) -> str:
        """The whole thread, hashed. The same decision documents get.

        Covers every comment together, so anything that changes the discussion
        changes it: a remark added, edited, deleted or reordered. That is what
        makes re-reading an unchanged thread cost one indexed lookup and stop.
        """
        return hashlib.sha256(self.markdown.encode("utf-8")).hexdigest()


def comment_document(
    task: Task, comments: list[Comment], *, parent_name: str = ""
) -> CommentDocument | None:
    """Build the thread document, or None when there is nothing worth keeping.

    None rather than an empty document, so a task whose comments are all
    reactions or bare links does not cost a retrievable row that says nothing.
    """
    # `None` filtered as well as empty text: Comment.parse returns None for a
    # comment it cannot use, and a caller that passes the raw list straight
    # through should not take the task's whole thread down with it.
    usable = [
        c
        for c in comments
        if c is not None
        and c.text.strip()
        and c.author.strip().lower() not in config.IGNORED_COMMENT_AUTHORS
    ]
    if not usable:
        return None

    body = "\n".join(
        line
        for comment in usable
        for line in _render(comment)
    )

    if len(body.strip()) < config.MIN_COMMENT_CHARS:
        log.debug(
            "comments on %s total %d characters, below the floor",
            task.id,
            len(body.strip()),
        )
        return None

    # How much the thread proves (ingestion guide, section 6). Labelled in the
    # header and the metadata whatever the tier; dropped only below the
    # configured floor, which by default admits every tier.
    evidence = quality.assess(task, usable)
    if quality.tier_rank(evidence.tier) < quality.tier_rank(config.MIN_EVIDENCE_TIER):
        log.info(
            "comments on %s are %s-evidence, below the %s floor (CLICKUP_MIN_EVIDENCE_TIER)",
            task.id,
            evidence.tier,
            config.MIN_EVIDENCE_TIER,
        )
        return None

    return CommentDocument(
        key=task_document_key(task, "comments"),
        # Unique against the description and each attachment, and still a link
        # that opens the task. ClickUp ignores the parameter.
        source_url=comment_thread_url(task),
        title=f"{task.name} (discussion)",
        markdown=_header(task, len(usable), evidence, parent_name=parent_name) + body + "\n",
        task_id=task.id,
        comment_count=len(usable),
        metadata={
            "clickup_task_id": task.id,
            "clickup_list_id": task.list_id,
            "clickup_list_name": task.list_name,
            "clickup_folder": task.folder_name,
            "clickup_space_id": task.space_id,
            "clickup_status": task.status,
            "clickup_is_subtask": task.is_subtask,
            "clickup_parent_id": task.parent_id,
            "clickup_comment_count": len(usable),
            "clickup_date_updated": task.date_updated,
            # The thread carried no sensitivity before, so a restricted
            # space's discussion was indistinguishable from an ordinary one.
            "clickup_sensitivity": sensitivity_for(task),
            **native.metadata(task),
            **evidence.metadata(),
            "document_kind": "task-comments",
        },
    )


def _render(comment: Comment) -> list[str]:
    """One comment as markdown.

    The author and the date are in the text, not only in metadata, because
    retrieval scores against content and because "who said this and when" is
    most of what makes a comment worth having. A reply is marked as one so the
    model can tell an aside from a statement.
    """
    when = _when(comment.posted_at)
    stamp = f" on {when}" if when else ""
    label = "replied" if comment.is_reply else "wrote"

    prefix = "> " if comment.is_reply else ""
    text = "\n".join(f"{prefix}{line}" for line in comment.text.strip().splitlines())

    return [f"**{comment.author}** {label}{stamp}:", "", text, ""]


def _header(
    task: Task, count: int, evidence: quality.Evidence, *, parent_name: str = ""
) -> str:
    """Which task this discussion belongs to, and how much it proves.

    A comment chunk retrieved on its own has to say what it is about. Without
    this, "she confirmed Thursday" arrives with no client, no project and no way
    to judge whether it applies. The evidence line is in the text for the same
    reason: the writer sees the chunk, and a low-tier thread has to announce
    itself where the writer reads.
    """
    lines = [f"# Discussion on: {task.name}", ""]

    lines += provenance_lines(task, parent_name)

    lines.append(f"Status: {task.status}")
    lines += native.header_lines(task)
    lines.append(f"Comments: {count}")
    lines += evidence.header_lines()
    lines.append(f"Source: {task.url}")
    lines.append("")

    return "\n".join(lines)
