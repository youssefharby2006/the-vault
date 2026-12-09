"""What the Vault already holds, and how far each sync has got.

Two questions a source connector has to answer before it does any work:

    do I already have this document, and is it still the same text?
    where did I get to last time?

Both are answered from the database rather than from the files on disk. A ledger
file survives a dropped table, and would then claim a document is indexed when
nothing can retrieve it. The database is what retrieval reads, so the database
is what gets asked.

`ingested_documents` is keyed the way `document_chunks` is keyed, on
(collection, source_path), so the answer here and the rows there cannot drift
apart. It is written only after the chunks commit.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import psycopg
import psycopg.rows

from ingestion_pipeline.load_embeddings import DEFAULT_DSN
from ingestion_pipeline.retry import is_transient_db, with_retries

log = logging.getLogger(__name__)

T = TypeVar("T")


def dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


@dataclass(frozen=True)
class DocumentState:
    """What the last successful ingest of one document recorded."""

    collection: str
    source_path: str
    document_key: str
    content_hash: str
    chunk_count: int
    title: str = ""
    # lookup also needs metadata: connector stale-write guards compare the
    # stored source version while holding the document lock.
    metadata: dict[str, Any] = field(default_factory=dict)


# The columns a DocumentState is built from. Shared by every query that builds
# one, so a field added to the dataclass cannot reach one SELECT and miss another.
_STATE_COLUMNS = "collection, source_path, document_key, content_hash, chunk_count, title"

LOOKUP_SQL = f"""
SELECT {_STATE_COLUMNS}, metadata
  FROM ingested_documents
 WHERE collection = %(collection)s
   AND source_path = %(source_path)s
"""

BY_METADATA_SQL = f"""
SELECT {_STATE_COLUMNS}
  FROM ingested_documents
 WHERE collection = %(collection)s
   AND metadata->>%(key)s = %(value)s
"""

RECORD_SQL = """
INSERT INTO ingested_documents (
    collection, source_path, document_key, source_url, title,
    content_hash, chunk_count, origin, sensitivity, metadata
)
VALUES (
    %(collection)s, %(source_path)s, %(document_key)s, %(source_url)s, %(title)s,
    %(content_hash)s, %(chunk_count)s, %(origin)s, %(sensitivity)s, %(metadata)s
)
ON CONFLICT (collection, source_path) DO UPDATE SET
    document_key = EXCLUDED.document_key,
    source_url   = EXCLUDED.source_url,
    title        = EXCLUDED.title,
    content_hash = EXCLUDED.content_hash,
    chunk_count  = EXCLUDED.chunk_count,
    origin       = EXCLUDED.origin,
    sensitivity  = EXCLUDED.sensitivity,
    metadata     = EXCLUDED.metadata,
    last_indexed = now()
"""

FORGET_SQL = """
DELETE FROM ingested_documents
 WHERE collection = %(collection)s
   AND source_path = %(source_path)s
"""

STALE_SQL = f"""
SELECT {_STATE_COLUMNS},
       metadata
  FROM ingested_documents
 WHERE collection = %(collection)s
   AND status = 'active'
 ORDER BY last_checked NULLS FIRST, source_path
 LIMIT %(limit)s
"""

MARK_CHECKED_SQL = """
UPDATE ingested_documents
   SET last_checked = now()
 WHERE collection = %(collection)s
   AND source_path = %(source_path)s
"""

READ_CURSOR_SQL = "SELECT position FROM sync_cursors WHERE name = %(name)s"

WRITE_CURSOR_SQL = """
INSERT INTO sync_cursors (name, position)
VALUES (%(name)s, %(position)s)
ON CONFLICT (name) DO UPDATE SET
    position   = GREATEST(sync_cursors.position, EXCLUDED.position),
    updated_at = now()
"""


def _run(description: str, url: str | None, work: Callable[[psycopg.Cursor], T]) -> T:
    """Run `work` on its own connection and commit, retrying a transient failure.

    Every function below is this with its own statement and its own row
    shaping. Rows come back as dicts, which is what DocumentState is built from.
    A read commits too, which costs nothing and keeps one shape for both.
    """

    def run() -> T:
        with psycopg.connect(url or dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                result = work(cur)
            conn.commit()
            return result

    return with_retries(run, description=description, should_retry=is_transient_db)


def lookup(collection: str, source_path: str, *, url: str | None = None) -> DocumentState | None:
    """What we hold for this document, or None if we have never indexed it."""
    row = _run(
        f"inventory lookup {source_path}",
        url,
        lambda cur: cur.execute(
            LOOKUP_SQL, {"collection": collection, "source_path": source_path}
        ).fetchone(),
    )
    return DocumentState(**row) if row else None


def documents_by_metadata(
    collection: str, key: str, value: str, *, url: str | None = None
) -> list[DocumentState]:
    """Everything indexed under one source-side id.

    What makes removal possible. A connector knows which documents a task
    *should* produce; this says which it *did* produce, and the difference is
    what has to come out of the index.

    Without it, a report whose text was deleted at the source stays retrievable
    and citable forever, because the task that carried it stops being eligible
    and nothing ever looks at it again.
    """
    return _run(
        f"inventory scan {key}={value}",
        url,
        lambda cur: [
            DocumentState(**row)
            for row in cur.execute(
                BY_METADATA_SQL, {"collection": collection, "key": key, "value": value}
            ).fetchall()
        ],
    )


def record(
    *,
    collection: str,
    source_path: str,
    document_key: str,
    source_url: str,
    title: str,
    content_hash: str,
    chunk_count: int,
    origin: str,
    sensitivity: str = "internal",
    metadata: dict[str, Any] | None = None,
    url: str | None = None,
) -> None:
    """Record a completed ingest.

    Called only after the chunks are committed, so a row here means "this exact
    text is retrievable", not "this document was attempted".
    """
    params = {
        "collection": collection,
        "source_path": source_path,
        "document_key": document_key,
        "source_url": source_url,
        "title": title,
        "content_hash": content_hash,
        "chunk_count": chunk_count,
        "origin": origin,
        "sensitivity": sensitivity,
        "metadata": json.dumps(metadata or {}),
    }
    _run(
        f"inventory record {source_path}",
        url,
        lambda cur: cur.execute(RECORD_SQL, params),
    )


def forget(collection: str, source_path: str, *, url: str | None = None) -> None:
    """Drop the inventory row. The chunks are deleted separately, and first."""
    _run(
        f"inventory forget {source_path}",
        url,
        lambda cur: cur.execute(
            FORGET_SQL, {"collection": collection, "source_path": source_path}
        ),
    )


def least_recently_checked(
    collection: str, *, limit: int | None, url: str | None = None
) -> list[DocumentState]:
    """The documents in this collection that have gone longest without a look.

    The same ordering the weekend refresh uses, and for the same reason: a run
    that stops partway resumes where it left off instead of starting at the top
    and re-checking the same head forever.

    `last_checked` is when a document was last *asked about*; `last_indexed` is
    when it was last written. Two columns, because a corpus being checked and
    found unchanged is indistinguishable from one nobody is checking otherwise.

    A `limit` of None or 0 returns every row. PostgreSQL reads LIMIT NULL as no
    limit, so the query is the same either way and nothing is interpolated.
    """
    return _run(
        f"stale scan {collection}",
        url,
        lambda cur: [
            DocumentState(**row)
            for row in cur.execute(
                STALE_SQL, {"collection": collection, "limit": limit or None}
            ).fetchall()
        ],
    )


def mark_checked(collection: str, source_path: str, *, url: str | None = None) -> None:
    """Record that this document was looked at, whether or not it had changed."""
    _run(
        f"mark checked {source_path}",
        url,
        lambda cur: cur.execute(
            MARK_CHECKED_SQL, {"collection": collection, "source_path": source_path}
        ),
    )


def read_cursor(name: str, *, url: str | None = None) -> int:
    """Where this sync got to, or 0 if it has never run.

    0 means the first poll asks for everything. That is the backfill, and it is
    a decision the caller can override by seeding the cursor before first run.
    """
    row = _run(
        f"read cursor {name}",
        url,
        lambda cur: cur.execute(READ_CURSOR_SQL, {"name": name}).fetchone(),
    )
    return int(row["position"]) if row else 0


def write_cursor(name: str, position: int, *, url: str | None = None) -> None:
    """Advance the watermark. Never moves backwards.

    Monotonic on purpose. A retry that processed an older tail, or a second
    poller nobody meant to start, must not rewind a watermark already earned: the
    documents between the two positions are indexed, and re-reading them costs a
    full sync for no new rows.

    GREATEST does that inside the statement, rather than as a read, a compare and
    a write, which two writers can interleave in exactly the way that loses the
    higher of the two.
    """
    _run(
        f"write cursor {name}",
        url,
        lambda cur: cur.execute(WRITE_CURSOR_SQL, {"name": name, "position": position}),
    )
