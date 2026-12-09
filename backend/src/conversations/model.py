"""A conversation and its messages, as data.

Two shapes rather than one, because the sidebar and the transcript want
different things: a list of thirty conversations should not carry three hundred
messages, and a `ConversationSummary` is what makes that a different query
rather than a filter applied after the fact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

Role = Literal["user", "assistant", "system"]


@dataclass(frozen=True)
class Message:
    """One turn.

    `sources` is read out of the metadata column rather than stored in columns
    of its own: the citation shape belongs to the API, and pinning it into the
    schema would mean a migration every time a citation grows a field.
    """

    id: int
    role: Role
    content: str
    turn_index: int
    created_at: datetime
    retrieved_chunk_ids: list[str] = field(default_factory=list)
    model: str | None = None
    latency_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict:
        """The shape the browser is given.

        `id` is a string because the front end treats message ids as opaque
        keys and already generates its own as strings while a turn is still
        streaming. Handing it a number here would mean two id types for one
        concept.
        """
        payload: dict[str, Any] = {
            "id": str(self.id),
            "author": self.role,
            "body": self.content,
            "turnIndex": self.turn_index,
            "createdAt": self.created_at.isoformat(),
        }

        sources = self.metadata.get("sources")
        if isinstance(sources, list) and sources:
            payload["sources"] = sources

        attachment = self.metadata.get("attachment")
        if isinstance(attachment, dict):
            payload["attachment"] = attachment

        # Present only on a turn that did not finish. The browser renders the
        # answer it has and says the rest is missing, rather than presenting a
        # truncated answer as a complete one.
        error = self.metadata.get("error")
        if isinstance(error, str):
            payload["error"] = error

        return payload


@dataclass(frozen=True)
class ConversationSummary:
    """One row in the sidebar. No messages."""

    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int

    def public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "createdAt": self.created_at.isoformat(),
            "updatedAt": self.updated_at.isoformat(),
            "messageCount": self.message_count,
        }


@dataclass(frozen=True)
class Conversation:
    """One conversation and its whole transcript."""

    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[Message] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "createdAt": self.created_at.isoformat(),
            "updatedAt": self.updated_at.isoformat(),
            "messages": [message.public() for message in self.messages],
        }
