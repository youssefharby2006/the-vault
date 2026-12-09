"""One reference: a file on a task or a link found in its text."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import datetime
from typing import Any

KINDS = frozenset({"file", "link"})
# `workspace` is a ClickUp Doc the workspace listing holds, whether or not a
# task links it. It has no task: `task_id` is empty.
FOUND_IN = frozenset({"attachments", "description", "comment", "workspace"})

# Providers whose content the Vault knows how to turn into text. A Loom is a
# video and a Figma is a canvas: both are kept as references so "where is the
# recording for this task" is answerable, and neither is ever opened.
READABLE_PROVIDERS = frozenset(
    {"clickup", "clickup_doc", "google_sheets", "google_docs", "google_slides", "google_drive", "web"}
)

PROVIDER_LABELS = {
    "clickup": "ClickUp file",
    "clickup_app": "ClickUp link",
    "clickup_doc": "ClickUp Doc",
    "google_sheets": "Google Sheet",
    "google_docs": "Google Doc",
    "google_slides": "Google Slides",
    "google_drive": "Google Drive file",
    "loom": "Loom recording",
    "figma": "Figma file",
    "hubspot_app": "HubSpot record",
    "web": "Web page",
}


@dataclass(frozen=True)
class Reference:
    """A file or link on a task, as the reference table stores it.

    `reference_id` is ClickUp's own id for a file in the task's attachment
    list, and a hash of (task, url) for a link found in text, so the same sheet
    linked from two tasks is two references and each task's list is complete on
    its own. `url` is normalised: a signed download link and a `#gid=0`
    fragment must not make one file look like two.
    """

    reference_id: str
    task_id: str
    task_url: str
    task_name: str
    list_id: str
    list_name: str
    kind: str
    provider: str
    title: str
    url: str
    extension: str = ""
    mimetype: str = ""
    size_bytes: int = 0
    found_in: str = "attachments"
    comment_id: str = ""
    # Which connector recorded it: `clickup` (the task columns are a task's)
    # or `notion` (they are a page's). Each connector's sweeps read only its
    # own rows, so a Notion page id is never checked against ClickUp and
    # counted as a deleted task.
    origin: str = "clickup"
    # Set by the store on read. Never part of identity.
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    removed_at: datetime | None = None
    last_open_status: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown reference kind {self.kind!r}")
        if self.found_in not in FOUND_IN:
            raise ValueError(f"unknown reference location {self.found_in!r}")

    @property
    def readable(self) -> bool:
        return self.provider in READABLE_PROVIDERS

    @property
    def label(self) -> str:
        """What an answer calls this reference."""
        if self.title:
            return self.title
        return PROVIDER_LABELS.get(self.provider, "Link")

    @property
    def is_clickup_file(self) -> bool:
        return self.provider == "clickup" and self.kind == "file"

    @property
    def is_task_attachment(self) -> bool:
        """Whether ClickUp lists it on the task, so the API can hand it back."""
        return self.found_in == "attachments" and not self.reference_id.startswith("link:")

    def as_state(self) -> dict[str, Any]:
        """A JSON-able copy for the graph state and the transcript."""
        data = asdict(self)
        for name in ("first_seen", "last_seen", "removed_at"):
            value = data.get(name)
            data[name] = value.isoformat() if isinstance(value, datetime) else None
        return data

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> "Reference":
        known = {f.name for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key not in known:
                continue
            if key in ("first_seen", "last_seen", "removed_at") and isinstance(value, str):
                try:
                    value = datetime.fromisoformat(value)
                except ValueError:
                    value = None
            kwargs[key] = value
        return cls(**kwargs)


@dataclass
class ReferenceDiff:
    """What one sync of a task's references changed."""

    added: int = 0
    removed: int = 0
    kept: int = 0


@dataclass(frozen=True)
class OpenFailure:
    """One reference the route could not read, and why, for the answer."""

    reference_id: str
    label: str
    url: str
    reason: str

    def as_state(self) -> dict[str, str]:
        return asdict(self)


class TaskNotFound(Exception):
    """ClickUp has no such task, or the connector's token cannot see it."""


class TaskOutOfScope(Exception):
    """The task exists but its list is outside what the connector reads."""


@dataclass(frozen=True)
class TaskFacts:
    """The task-level columns of the reference table, for a task lookup."""

    task_id: str
    task_url: str
    task_name: str = ""
    list_id: str = ""
    list_name: str = ""
