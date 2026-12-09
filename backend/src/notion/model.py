"""Typed contracts for what Notion returns and what the Vault indexes.

Parsed defensively, like clickup/model.py: every field is read with a default,
unknown fields are ignored, and nothing here raises on a payload whose shape
has drifted. A page that cannot be understood is skipped and reported, never a
crash that takes down a poll with other pages to get through.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# The slug rules are shared with ClickUp on purpose: the key becomes the
# markdown filename, the filename becomes source_name on every chunk, and both
# connectors want the same words-first, filesystem-safe shape for it.
from clickup.model import slugify
from ingestion_pipeline.document import content_hash as canonical_hash
from notion import config
from notion.config import normalise_id

PAGE_ID_HEX = r"[0-9a-fA-F]{32}"
PAGE_ID_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
PAGE_ID_RE = re.compile(rf"^(?:{PAGE_ID_HEX}|{PAGE_ID_UUID})$")

# Every spelling of a page link Notion hands out: notion.so/<slug>-<id>,
# notion.so/<workspace>/<slug>-<id>, notion.site/..., app.notion.com/p/<id>,
# with or without a query. The id is the last 32 hex digits before the query.
PAGE_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:[a-z0-9-]+\.)?notion\.(?:so|site|com)/"
    rf"(?:[^?#\s]*?)(?:[-/]|p/)?({PAGE_ID_HEX}|{PAGE_ID_UUID})(?:[?#].*)?$",
    re.IGNORECASE,
)


def _text(value: Any, default: str = "") -> str:
    return value.strip() if isinstance(value, str) else default


def iso_to_ms(timestamp: Any) -> int:
    """A Notion ISO-8601 timestamp as epoch milliseconds, 0 when unusable.

    Milliseconds because sync_cursors.position is an integer and the ClickUp
    cursor already speaks epoch milliseconds; one unit for every watermark.
    """
    if not isinstance(timestamp, str) or not timestamp.strip():
        return 0
    try:
        parsed = datetime.fromisoformat(timestamp.strip().replace("Z", "+00:00"))
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def when(epoch_ms: int) -> str:
    """An epoch-millisecond stamp as a date, or "" when there is none."""
    if not epoch_ms:
        return ""
    try:
        return datetime.fromtimestamp(epoch_ms / 1000, timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, OSError, OverflowError):
        return ""


def page_id_from_url(url: str) -> str | None:
    """The 32-hex page id inside a Notion link, or None for any other link."""
    match = PAGE_URL_RE.match((url or "").strip())
    return normalise_id(match.group(1)) if match else None


def page_id_from_token(token: str) -> str | None:
    """The page id a bare id or a link names, or None."""
    token = (token or "").strip()
    if PAGE_ID_RE.match(token):
        return normalise_id(token)
    return page_id_from_url(token)


def page_url(page_id: str) -> str:
    """The one spelling of a page's address, and the identity its rows share.

    Notion's own `url` field carries the page title, which changes on a
    rename; this does not, so a renamed page is replaced under the same
    identity rather than indexed a second time. notion.so resolves a bare id.
    """
    return f"https://www.notion.so/{normalise_id(page_id)}"


def plain_text(rich: Any) -> str:
    """The flattened text of a rich-text array, links kept.

    A link applied to a run of text does not appear in plain_text, so a pasted
    card would be invisible to retrieval and to the reference sweep, the same
    failure ClickUp had with bookmark blocks. A run that carries an href
    different from its own text is emitted as a markdown link.
    """
    if not isinstance(rich, list):
        return ""

    parts: list[str] = []
    for item in rich:
        if not isinstance(item, dict):
            continue
        text = item.get("plain_text")
        if not isinstance(text, str):
            text = ""
        href = item.get("href")
        if isinstance(href, str) and href.strip() and href.strip() != text.strip():
            parts.append(f"[{text}]({href.strip()})")
        else:
            parts.append(text)
    return "".join(parts)


@dataclass(frozen=True)
class Page:
    """One Notion page, reduced to what this connector needs.

    `has_status` and `status_name` carry the eligibility signal together: a
    database row has a status property (set or not), an ordinary page does
    not, and the two mean different things to `is_finished`.
    """

    id: str
    title: str
    last_edited_ms: int
    created_ms: int = 0
    archived: bool = False
    parent_type: str = ""
    parent_id: str = ""
    parent_title: str = ""
    has_status: bool = False
    status_name: str = ""
    # What the page says about itself, when the source says anything: the
    # handout export carries `sensitivity` and `nature`; the API carries
    # neither. Copied into every document's metadata.
    sensitivity: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return page_url(self.id)

    @property
    def is_finished(self) -> bool:
        """Whether this page's content is ready to enter the index.

        An archived or trashed page is withdrawn work whatever its status
        says. A page with no status property is an ordinary shared page and
        eligible, because sharing it is the decision. A page with one (a
        database row) follows the configured finished-status names, and an
        unset status is not finished.
        """
        if self.archived:
            return False
        if not self.has_status:
            return True
        return self.status_name.lower() in config.FINISHED_STATUS_NAMES

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Page | None":
        identifier = normalise_id(_text(raw.get("id")))
        if not identifier:
            return None

        title = ""
        has_status = False
        status_name = ""
        properties = raw.get("properties")
        if isinstance(properties, dict):
            for value in properties.values():
                if not isinstance(value, dict):
                    continue
                if value.get("type") == "title":
                    title = plain_text(value.get("title")).strip()
                if value.get("type") == "status":
                    has_status = True
                    status = value.get("status")
                    if isinstance(status, dict):
                        status_name = _text(status.get("name"))

        parent = raw.get("parent") if isinstance(raw.get("parent"), dict) else {}
        parent_type = _text(parent.get("type"))
        parent_id = normalise_id(_text(parent.get(parent_type))) if parent_type else ""

        return cls(
            id=identifier,
            title=title or "Untitled",
            last_edited_ms=iso_to_ms(raw.get("last_edited_time")),
            created_ms=iso_to_ms(raw.get("created_time")),
            archived=bool(raw.get("archived")) or bool(raw.get("in_trash")),
            parent_type=parent_type,
            parent_id=parent_id,
            has_status=has_status,
            status_name=status_name,
        )


@dataclass(frozen=True)
class NotionComment:
    """One comment on a page, with its thread identity kept."""

    id: str
    discussion_id: str
    text: str
    author_id: str
    created_ms: int

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "NotionComment | None":
        identifier = _text(raw.get("id"))
        if not identifier:
            return None

        text = plain_text(raw.get("rich_text")).strip()
        if not text:
            return None

        created_by = raw.get("created_by") if isinstance(raw.get("created_by"), dict) else {}

        return cls(
            id=identifier,
            discussion_id=_text(raw.get("discussion_id")),
            text=text,
            author_id=_text(created_by.get("id")),
            created_ms=iso_to_ms(raw.get("created_time")),
        )


@dataclass(frozen=True)
class FileBlock:
    """One uploaded file on a page: a `file` or `pdf` block Notion hosts.

    `url` is the signed download link and expires within the hour, so it is
    used by the poll that read it and never stored anywhere.
    """

    block_id: str
    name: str
    url: str

    @property
    def extension(self) -> str:
        if "." in self.name:
            return self.name.rsplit(".", 1)[-1].lower()
        return ""


@dataclass(frozen=True)
class PageDocument:
    """One unit of ingestion: markdown plus the identity it is stored under.

    The same contract as clickup.model.VaultDocument. `source_path` is the
    identity the inventory and the chunk table are keyed on, built from
    Notion's own stable ids, never from a signed download URL or a title.
    """

    key: str
    source_url: str
    title: str
    markdown: str
    page_id: str
    kind: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def source_path(self) -> str:
        return self.source_url

    @property
    def content_hash(self) -> str:
        """The one canonical hash, shared with the corpus and the sweep.

        It folds whitespace class, so the same page served with a no-break
        space where a space was is not re-embedded to store text nobody can
        tell apart.
        """
        return canonical_hash(self.markdown)

    @property
    def sensitivity(self) -> str:
        return str(self.metadata.get("sensitivity") or config.SENSITIVITY)


def document_key(page: Page, suffix: str) -> str:
    """A readable, unique, filesystem-safe name for one document.

    Words first so keyword search and citations have something to work with,
    then the page id so two pages with one name stay apart.
    """
    return f"notion_{slugify(page.title)}_{page.id}_{suffix}"
