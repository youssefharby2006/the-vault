"""Typed contracts for what ClickUp returns and what the Vault indexes.

Parsed defensively. Every field is read with a default, unknown fields are
ignored, and nothing here raises on a payload whose shape has drifted: a task
that cannot be understood is skipped and reported, never a crash that takes down
a poll that had twenty other tasks to get through.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

# What counts as finished. Deliberately not a constant: the same workspace
# disagrees with itself.
#
#   SOLVE / REE lists:  qa, client qa, cancelled -> type "done"
#                       Closed                   -> type "closed"
#   FMS Website Build:  done                     -> type "done"
#                       Closed                   -> type "closed"
#
# So type "done" means "abandoned or still in review" in one space and "finished"
# in another. Only "closed" is unambiguous everywhere, which is why it is the
# default, and why a deployment that wants more has to say so per status name
# rather than by widening the type.
from clickup import config as _config


def _text(value: Any, default: str = "") -> str:
    return value.strip() if isinstance(value, str) else default


# ClickUp files a list that sits outside any folder under a placeholder folder
# literally named "hidden", flagged `"hidden": true` in the raw object. Nobody
# made it and it names nothing, but the folder name is read as the client key
# and printed into every document header, so it came out as "Folder: hidden":
# noise that was embedded, retrieved and cited. Found 2026-09-21 by a real-data
# sanitization run, where "hidden" was 11 of the 13 surviving "client codes".
HIDDEN_FOLDER_NAME = "hidden"


def folder_label(name: Any, *, hidden: Any = False) -> str:
    """The folder's name, or "" for ClickUp's placeholder folder."""
    text = _text(name)
    if hidden is True or text.strip().lower() == HIDDEN_FOLDER_NAME:
        return ""
    return text


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def slugify(value: str, limit: int = 60) -> str:
    """A readable, filesystem-safe fragment of a title.

    This ends up as `source_name` on every chunk, which is part of the generated
    tsvector, so it is worth being words rather than an opaque id: keyword search
    scores against it, and a citation shows it to a consultant.
    """
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return slug[:limit].strip("-") or "task"


@dataclass(frozen=True)
class Attachment:
    """One file on a task."""

    id: str
    title: str
    extension: str
    mimetype: str
    size: int
    url: str

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Attachment | None":
        identifier = _text(raw.get("id"))
        if not identifier:
            return None

        title = _text(raw.get("title")) or _text(raw.get("name")) or identifier

        # `extension` is sometimes absent and sometimes carries a dot. Falling
        # back to the filename keeps a usable answer either way, and the bytes
        # are checked against their magic number before parsing regardless.
        extension = _text(raw.get("extension")).lstrip(".").lower()
        if not extension and "." in title:
            extension = title.rsplit(".", 1)[-1].lower()

        return cls(
            id=identifier,
            title=title,
            extension=extension,
            mimetype=_text(raw.get("mimetype")),
            size=_int(raw.get("size")),
            url=_text(raw.get("url")) or _text(raw.get("url_w_host")),
        )


def _block_links(blocks: list[Any]) -> list[str]:
    """The links a comment's rich-text blocks carry, in order, each once."""
    found: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        candidates: list[Any] = []
        if block.get("type") == "bookmark":
            bookmark = block.get("bookmark")
            if isinstance(bookmark, dict):
                candidates.append(bookmark.get("url"))
        attributes = block.get("attributes")
        if isinstance(attributes, dict):
            candidates.append(attributes.get("link"))
        for candidate in candidates:
            url = _text(candidate)
            if url.startswith(("http://", "https://")) and url not in found:
                found.append(url)
    return found


@dataclass(frozen=True)
class Comment:
    """One comment on a task.

    Comments are metadata about the work rather than the work itself: who chased
    what, why a decision went the way it did, what the client said on a call.
    They are kept apart from the documents for that reason, and `/work` is how
    somebody asks for them.
    """

    id: str
    text: str
    author: str
    posted_at: int
    reply_count: int = 0
    is_reply: bool = False
    parent_comment_id: str = ""

    @classmethod
    def parse(cls, raw: dict[str, Any], *, parent_comment_id: str = "") -> "Comment | None":
        identifier = _text(raw.get("id"))
        if not identifier:
            return None

        # `comment_text` is the flattened version and is what we want. `comment`
        # is an array of rich-text blocks, and reassembling it here would mean
        # reimplementing ClickUp's renderer to gain formatting nobody retrieves
        # on.
        blocks = raw.get("comment")
        if not isinstance(blocks, list):
            blocks = []

        text = _text(raw.get("comment_text"))
        if not text:
            text = " ".join(
                _text(b.get("text")) for b in blocks if isinstance(b, dict)
            ).strip()

        # A link pasted as a card is a `bookmark` block, and a link applied to
        # a run of text is an attribute on it. Neither appears in the flattened
        # text, so a card in a comment was invisible to the reference sweep and
        # to retrieval (seen live 2026-09-07). Appended, one per line, when the
        # text does not already carry the URL.
        for url in _block_links(blocks):
            if url not in text:
                text = f"{text}\n{url}" if text else url

        if not text:
            return None

        user = raw.get("user") if isinstance(raw.get("user"), dict) else {}

        return cls(
            id=identifier,
            text=text,
            author=_text(user.get("username")) or _text(user.get("email")) or "unknown",
            posted_at=_int(raw.get("date")),
            reply_count=_int(raw.get("reply_count")),
            is_reply=bool(parent_comment_id),
            parent_comment_id=parent_comment_id,
        )


@dataclass(frozen=True)
class ChecklistItem:
    name: str
    resolved: bool


@dataclass(frozen=True)
class Checklist:
    """One checklist on a task: a name and its ticked or unticked items."""

    name: str
    items: tuple[ChecklistItem, ...]

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Checklist | None":
        items = tuple(
            ChecklistItem(name=_text(entry.get("name")), resolved=entry.get("resolved") is True)
            for entry in (raw.get("items") or [])
            if isinstance(entry, dict) and _text(entry.get("name"))
        )
        name = _text(raw.get("name"))
        if not items and not name:
            return None
        return cls(name=name, items=items)


def _usernames(value: Any) -> tuple[str, ...]:
    """The usernames in a list of ClickUp user objects. Emails are left out.

    The same choice `fields._people` makes: a name says who did the work, an
    address adds nothing a question asks for and would travel with every chunk.
    """
    if not isinstance(value, list):
        return ()
    names = []
    for entry in value:
        if isinstance(entry, dict):
            name = _text(entry.get("username"))
            if name:
                names.append(name)
    return tuple(names)


@dataclass(frozen=True)
class Task:
    """One ClickUp task, reduced to what this connector needs."""

    id: str
    name: str
    url: str
    status: str
    status_type: str
    list_id: str
    list_name: str
    space_id: str
    folder_name: str
    date_updated: int
    description: str
    parent_id: str = ""
    attachments: tuple[Attachment, ...] = field(default_factory=tuple)
    archived: bool = False
    # ClickUp's own custom field objects, untouched. Rendered by clickup.fields
    # at document-build time rather than here, because what is worth showing is
    # a policy question (credentials never, formulas never, empties never) and
    # this dataclass is a shape, not a policy.
    custom_fields: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    # The native fields the ingestion guide's quick reference answers from:
    # who built it (`assignees`, there is no executor field), how long it took
    # (`time_spent`), how big it was meant to be (`time_estimate`), when. All
    # defaulted, so a Task built from the gateway's flat listing, which has
    # them, and one built from an older payload, which does not, both parse.
    # Rendered by clickup.native, for the same reason custom_fields are
    # rendered by clickup.fields: what to show is a policy, this is a shape.
    assignees: tuple[str, ...] = ()
    priority: str = ""
    tags: tuple[str, ...] = ()
    date_created: int = 0
    date_closed: int = 0
    due_date: int = 0
    time_estimate_ms: int = 0
    time_spent_ms: int = 0
    checklists: tuple[Checklist, ...] = ()

    @property
    def is_indexable(self) -> bool:
        """Whether the corpus may hold this task at all.

        Finished work, or anything in a reference space: a template never
        closes, so for those spaces the status says nothing about whether the
        text is ready to be read. Archived is withdrawn either way.
        """
        if self.archived:
            return False
        if self.space_id and self.space_id in _config.REFERENCE_SPACE_IDS:
            return True
        return self.is_finished

    @property
    def is_finished(self) -> bool:
        """Whether this task's output is ready to enter the corpus.

        A status named in CLICKUP_FINISHED_STATUSES wins outright, so a list
        whose terminal state is `done` can be opted in by name without dragging
        every other list's `cancelled` in with it.

        An archived task is withdrawn work whatever its status says, and leaves
        the index the way a reopened one does. Nothing read the flag before, so
        an archived task stayed searchable, citable and openable indefinitely.
        """
        if self.archived:
            return False

        if self.status and self.status.lower() in _config.FINISHED_STATUS_NAMES:
            return True

        return self.status_type in _config.FINISHED_STATUS_TYPES

    @property
    def is_subtask(self) -> bool:
        return bool(self.parent_id)

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Task | None":
        identifier = _text(raw.get("id"))
        if not identifier:
            return None

        status_raw = raw.get("status")
        # `status` is an object on the task endpoint and a bare string on some
        # list responses. Both are handled rather than assuming one.
        if isinstance(status_raw, dict):
            status = _text(status_raw.get("status"))
            status_type = _text(status_raw.get("type")).lower()
        else:
            status = _text(status_raw)
            status_type = ""

        container = raw.get("list") if isinstance(raw.get("list"), dict) else {}
        folder = raw.get("folder") if isinstance(raw.get("folder"), dict) else {}
        space = raw.get("space") if isinstance(raw.get("space"), dict) else {}
        parent = raw.get("parent")

        attachments = tuple(
            attachment
            for entry in (raw.get("attachments") or [])
            if isinstance(entry, dict)
            and (attachment := Attachment.parse(entry)) is not None
        )

        return cls(
            id=identifier,
            name=_text(raw.get("name")) or identifier,
            url=_text(raw.get("url")) or f"https://app.clickup.com/t/{identifier}",
            status=status,
            status_type=status_type,
            list_id=_text(container.get("id")),
            list_name=_text(container.get("name")),
            space_id=_text(space.get("id")),
            folder_name=folder_label(folder.get("name"), hidden=folder.get("hidden")),
            date_updated=_int(raw.get("date_updated")),
            # markdown_description is already markdown. text_content is the same
            # content with the structure flattened out, so it is only a fallback.
            # markdown_description is already markdown. text_content is the same
            # content with the structure flattened out, so it is only a fallback.
            description=_text(raw.get("markdown_description"))
            or _text(raw.get("text_content"))
            or _text(raw.get("description")),
            parent_id=_text(parent) if isinstance(parent, str) else "",
            attachments=attachments,
            archived=raw.get("archived") is True,
            custom_fields=tuple(
                entry
                for entry in (raw.get("custom_fields") or [])
                if isinstance(entry, dict)
            ),
            assignees=_usernames(raw.get("assignees")),
            # `priority` is an object with a `priority` name ("high") or null.
            priority=_text((raw.get("priority") or {}).get("priority"))
            if isinstance(raw.get("priority"), dict)
            else "",
            tags=tuple(
                name
                for entry in (raw.get("tags") or [])
                if isinstance(entry, dict) and (name := _text(entry.get("name")))
            ),
            date_created=_int(raw.get("date_created")),
            date_closed=_int(raw.get("date_closed")) or _int(raw.get("date_done")),
            due_date=_int(raw.get("due_date")),
            time_estimate_ms=_int(raw.get("time_estimate")),
            time_spent_ms=_int(raw.get("time_spent")),
            checklists=tuple(
                checklist
                for entry in (raw.get("checklists") or [])
                if isinstance(entry, dict) and (checklist := Checklist.parse(entry)) is not None
            ),
        )


@dataclass(frozen=True)
class VaultDocument:
    """One unit of ingestion: markdown plus the identity it will be stored under.

    `source_path` is the identity. It is what `document_chunks.source_path`
    holds, what the inventory is keyed on, and what a replace deletes by. It is
    built from ClickUp's own ids, never from a download URL: those are signed and
    expire within minutes, so a URL-derived identity would change on every fetch
    and index the same report again and again.

    `source_url` is what a consultant clicks in a citation. It points at the
    task, because a five-minute signed link is a dead link by the time anyone
    reads the answer.
    """

    key: str
    source_url: str
    title: str
    markdown: str
    task_id: str
    kind: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def source_path(self) -> str:
        """The identity, which today is the same string as the citation URL.

        parser.py builds `document_chunks.source_path` by reading `source_url`
        out of the page's front matter, so the two cannot differ while that
        holds. Naming it separately keeps the two ideas apart at this boundary:
        if the pipeline ever stores identity and citation target as distinct
        columns, only this property changes.

        The consequence is that the citation URL has to be unique per document,
        which is why an attachment carries `?attachment=<id>`. ClickUp ignores
        the parameter and still opens the task, so the link a consultant clicks
        works while the identity stays distinct.
        """
        return self.source_url

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.markdown.encode("utf-8")).hexdigest()
