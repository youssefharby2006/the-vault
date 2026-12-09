"""Every SQL statement conversations need, and no policy.

Same connection discipline as auth/store.py: one short-lived `psycopg.connect`
per operation.

**Every function that reads or lists a conversation takes a `user_id`.** Not as
a courtesy: there is deliberately no `get(conversation_id)` for a caller to
reach for and forget to scope. A row that belongs to someone else is
indistinguishable from a row that does not exist, at this layer and at the HTTP
layer above it.

`append` is the one exception, and it is deliberate. Its INSERT computes the
turn number inside the statement, from the conversation's own messages, and a
conversation id that does not exist is already refused by the foreign key. Its
caller reaches it only through `resolve_target`, which has checked ownership.
Adding a second ownership test inside that statement means restructuring an
aggregate whose whole point is to be indivisible, to guard a path with no
second entrance. If a second entrance ever appears, scope it there or here,
but do not leave it unscoped.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import psycopg.errors
import psycopg.rows

from conversations.model import Conversation, ConversationSummary, Message, Role

log = logging.getLogger(__name__)

DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"

# A conversation with more turns than this is not a conversation anyone is
# reading; it is a runaway loop. The cap keeps one transcript from becoming a
# response the browser cannot render.
MAX_MESSAGES_RETURNED = 500


def dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


@contextmanager
def _cursor() -> Iterator[psycopg.Cursor]:
    with psycopg.connect(dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            yield cur


def _summary(row: dict[str, Any]) -> ConversationSummary:
    return ConversationSummary(
        id=row["id"],
        title=row["title"] or "New conversation",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        message_count=int(row.get("message_count") or 0),
    )


def _message(row: dict[str, Any]) -> Message:
    metadata = row.get("metadata")
    return Message(
        id=int(row["id"]),
        role=row["role"],
        content=row["content"],
        turn_index=int(row["turn_index"]),
        created_at=row["created_at"],
        retrieved_chunk_ids=list(row.get("retrieved_chunk_ids") or []),
        model=row.get("model"),
        latency_ms=row.get("latency_ms"),
        metadata=metadata if isinstance(metadata, dict) else {},
    )


# ------------------------------------------------------------- conversations


def list_for_user(user_id: str, *, limit: int = 100) -> list[ConversationSummary]:
    """The sidebar's query. Archived conversations are not in it.

    The message count comes from a lateral count rather than a join with a
    GROUP BY, so a conversation with no messages still appears with zero
    instead of vanishing.
    """
    with _cursor() as cur:
        cur.execute(
            """
            SELECT c.id::text, c.title, c.created_at, c.updated_at,
                   (SELECT count(*) FROM messages m
                     WHERE m.conversation_id = c.id) AS message_count
              FROM conversations c
             WHERE c.user_id = %(user_id)s
               AND c.is_archived = false
             ORDER BY c.updated_at DESC
             LIMIT %(limit)s
            """,
            {"user_id": user_id, "limit": limit},
        )
        return [_summary(row) for row in cur.fetchall()]


def create(user_id: str, *, title: str) -> ConversationSummary:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO conversations (user_id, title)
            VALUES (%s, %s)
            RETURNING id::text, title, created_at, updated_at, 0 AS message_count
            """,
            (user_id, title),
        )
        row = cur.fetchone()
        assert row is not None
        return _summary(row)


def get(conversation_id: str, user_id: str) -> Conversation | None:
    """One conversation with its transcript, or None if it is not this person's.

    Two queries rather than a join, because a join would repeat the
    conversation's columns once per message and this way the transcript can be
    capped independently.
    """
    with _cursor() as cur:
        cur.execute(
            """
            SELECT id::text, title, created_at, updated_at
              FROM conversations
             WHERE id = %(id)s AND user_id = %(user_id)s
            """,
            {"id": conversation_id, "user_id": user_id},
        )
        header = cur.fetchone()
        if header is None:
            return None

        cur.execute(
            """
            SELECT id, role, content, turn_index, created_at,
                   retrieved_chunk_ids, model, latency_ms, metadata
              FROM messages
             WHERE conversation_id = %(id)s
             ORDER BY turn_index ASC
             LIMIT %(limit)s
            """,
            {"id": conversation_id, "limit": MAX_MESSAGES_RETURNED},
        )
        return Conversation(
            id=header["id"],
            title=header["title"] or "New conversation",
            created_at=header["created_at"],
            updated_at=header["updated_at"],
            messages=[_message(row) for row in cur.fetchall()],
        )


def owns(conversation_id: str, user_id: str) -> bool:
    """Whether this person may write to this conversation.

    Its own query because the write path needs the answer without paying for
    the transcript, and because `/api/ask` has to know before it starts
    streaming rather than after.
    """
    with _cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM conversations
             WHERE id = %s AND user_id = %s AND is_archived = false
            """,
            (conversation_id, user_id),
        )
        return cur.fetchone() is not None


def delete(conversation_id: str, user_id: str) -> bool:
    """Remove it and its messages. The cascade is the schema's job."""
    with _cursor() as cur:
        cur.execute(
            "DELETE FROM conversations WHERE id = %s AND user_id = %s",
            (conversation_id, user_id),
        )
        return cur.rowcount > 0


def set_title(conversation_id: str, user_id: str, title: str) -> bool:
    """Replace the title. Scoped to the owner, like every other write here."""
    with _cursor() as cur:
        cur.execute(
            "UPDATE conversations SET title = %s WHERE id = %s AND user_id = %s",
            (title, conversation_id, user_id),
        )
        return cur.rowcount > 0


def _like_pattern(text: str) -> str:
    """`text` as a substring pattern, with LIKE's own wildcards taken literally.

    Backslash is LIKE's default escape character in PostgreSQL, so escaping it
    first and then % and _ makes a search for "50%" find "50%" rather than
    everything starting with 50.
    """
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search(user_id: str, text: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """This person's conversations whose title or any turn contains `text`.

    Case-insensitive substring match, most recently active first. `match` is
    the first turn containing the text, or None when only the title matched.

    ILIKE rather than full-text search, because a person looking for a chat
    types a fragment they remember, a client's name or half a word, which a
    stemmed query misses. At one person's few hundred conversations a scan is
    cheaper than an index nobody has sized.
    """
    with _cursor() as cur:
        cur.execute(
            """
            SELECT c.id::text AS id, c.title, c.updated_at,
                   (SELECT m.content FROM messages m
                     WHERE m.conversation_id = c.id
                       AND m.content ILIKE %(pattern)s
                     ORDER BY m.turn_index
                     LIMIT 1) AS match
              FROM conversations c
             WHERE c.user_id = %(user_id)s
               AND c.is_archived = false
               AND (c.title ILIKE %(pattern)s
                    OR EXISTS (SELECT 1 FROM messages m
                                WHERE m.conversation_id = c.id
                                  AND m.content ILIKE %(pattern)s))
             ORDER BY c.updated_at DESC
             LIMIT %(limit)s
            """,
            {"user_id": user_id, "pattern": _like_pattern(text), "limit": limit},
        )
        return list(cur.fetchall())


# ------------------------------------------------------------------ messages


def append(
    conversation_id: str,
    *,
    role: Role,
    content: str,
    retrieved_chunk_ids: list[str] | None = None,
    model: str | None = None,
    latency_ms: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> Message:
    """Add a turn, with the server assigning its position.

    The turn number is computed inside the INSERT rather than read first and
    written second, so there is no window between the two for another request to
    use. Two requests can still both compute the same number under READ
    COMMITTED; the UNIQUE constraint rejects the loser, and the retry below
    recomputes against the row that won.
    """
    parameters = {
        "conversation_id": conversation_id,
        "role": role,
        "content": content,
        "chunk_ids": retrieved_chunk_ids or None,
        "model": model,
        "latency_ms": latency_ms,
        "metadata": json.dumps(metadata or {}),
    }

    # Two attempts, not a loop. A second collision on the same conversation
    # would mean three simultaneous questions in one thread, which is not a
    # thing a person does, and an unbounded retry would hide a real problem.
    for attempt in range(2):
        try:
            with _cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO messages (
                        conversation_id, role, content, turn_index,
                        retrieved_chunk_ids, model, latency_ms, metadata
                    )
                    SELECT %(conversation_id)s, %(role)s, %(content)s,
                           COALESCE(MAX(turn_index) + 1, 0),
                           %(chunk_ids)s, %(model)s, %(latency_ms)s,
                           %(metadata)s::jsonb
                      FROM messages
                     WHERE conversation_id = %(conversation_id)s
                    RETURNING id, role, content, turn_index, created_at,
                              retrieved_chunk_ids, model, latency_ms, metadata
                    """,
                    parameters,
                )
                row = cur.fetchone()
                assert row is not None
                return _message(row)
        except psycopg.errors.UniqueViolation:
            if attempt == 1:
                raise
            log.warning(
                "Turn index collision in conversation %s, retrying",
                conversation_id,
            )

    raise RuntimeError("unreachable")


def recent_turns(
    conversation_id: str,
    *,
    user_id: str,
    limit: int,
    sources: Collection[str] | None = None,
) -> list[Message]:
    """The last `limit` turns of this person's conversation, oldest first.

    This is what becomes the planner's `history`. Taken from the end because
    the turns that disambiguate "what about the second one" are the recent
    ones, and reversed afterwards because a prompt reads forwards.

    Scoped to `user_id` in the query rather than trusting the caller, because
    of what this particular read feeds: an id belonging to someone else would
    put their conversation into this person's prompt. The caller does check
    ownership first, through `resolve_target`; this is the second lock on the
    same door, and it costs one join.

    With `sources`, only turns whose recorded source is one of them count. A
    turn with no recorded source never does: `metadata->>'source'` is NULL for
    it, and NULL matches nothing, which is the reading the caller wants. The
    cap applies after the filter, so the caller gets `limit` turns it may use
    rather than `limit` turns minus the ones it may not.
    """
    parameters: dict[str, Any] = {
        "id": conversation_id,
        "user_id": user_id,
        "limit": limit,
    }
    source_filter = ""
    if sources is not None:
        source_filter = "AND m.metadata->>'source' = ANY(%(sources)s)"
        parameters["sources"] = list(sources)

    with _cursor() as cur:
        cur.execute(
            f"""
            SELECT m.id, m.role, m.content, m.turn_index, m.created_at,
                   m.retrieved_chunk_ids, m.model, m.latency_ms, m.metadata
              FROM messages m
              JOIN conversations c ON c.id = m.conversation_id
             WHERE m.conversation_id = %(id)s
               AND c.user_id = %(user_id)s
               AND m.role IN ('user', 'assistant')
               {source_filter}
             ORDER BY m.turn_index DESC
             LIMIT %(limit)s
            """,
            parameters,
        )
        return [_message(row) for row in reversed(cur.fetchall())]
