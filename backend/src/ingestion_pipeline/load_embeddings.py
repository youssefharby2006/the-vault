"""Load the pipeline's JSON embeddings into PostgreSQL.

Usage:
    python ingestion_pipeline/load_embeddings.py [--dir DIR] [--dsn DSN]

Writes both tables defined in src/db/chunks.sql:
    document_chunks     one row per chunk, upserted on (collection, chunk_id)
    ingestion_manifest  one row per chunk file, so a later run can tell what
                        changed without re-reading every chunk (FR-22 to FR-25)

Requires PostgreSQL with pgvector and chunks.sql applied. DATABASE_URL overrides
the local docker-compose default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

import psycopg

from ingestion_pipeline.document import EMBEDDED_DIR, url_spellings
from ingestion_pipeline.retry import is_transient_db, with_retries

log = logging.getLogger(__name__)

DEFAULT_DIR = EMBEDDED_DIR
DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"

def upsert_sql(table: str, *, with_pipeline: bool = False) -> str:
    """The chunk upsert for `table`. One shape serves all three chunk tables.

    `table` is spliced into the text, so it must be a trusted constant, never
    input. load_rows admits only the names in its TABLES.
    """
    pipeline_column = ", source_pipeline" if with_pipeline else ""
    pipeline_value = ", %(source_pipeline)s" if with_pipeline else ""
    # A conflicting chunk must never be reassigned to another source document.
    ownership = ""
    if with_pipeline:
        ownership = (
            f"WHERE {table}.source_pipeline = EXCLUDED.source_pipeline "
            f"AND {table}.source_path = EXCLUDED.source_path"
        )
    return f"""
INSERT INTO {table} (
    collection, chunk_id, manifest_path, source_path, source_name,
    chunk_index, token_count, header_path, header_text, content,
    metadata, embedding_model, embedding{pipeline_column}
)
VALUES (
    %(collection)s, %(chunk_id)s, %(manifest_path)s, %(source_path)s,
    %(source_name)s, %(chunk_index)s, %(token_count)s, %(header_path)s,
    %(header_text)s, %(content)s, %(metadata)s, %(embedding_model)s,
    %(embedding)s::halfvec{pipeline_value}
)
ON CONFLICT (collection, chunk_id) DO UPDATE SET
    manifest_path   = EXCLUDED.manifest_path,
    source_path     = EXCLUDED.source_path,
    source_name     = EXCLUDED.source_name,
    chunk_index     = EXCLUDED.chunk_index,
    token_count     = EXCLUDED.token_count,
    header_path     = EXCLUDED.header_path,
    header_text     = EXCLUDED.header_text,
    content         = EXCLUDED.content,
    metadata        = EXCLUDED.metadata,
    embedding_model = EXCLUDED.embedding_model,
    embedding       = EXCLUDED.embedding::halfvec
{ownership}
"""


def delete_sql(table: str, *, with_pipeline: bool = False) -> str:
    """One source's chunks out of `table`, scoped to one collection.

    The same rule as upsert_sql: `table` must be a trusted constant.
    """
    pipeline_filter = " AND source_pipeline = %(source_pipeline)s" if with_pipeline else ""
    return f"""
DELETE FROM {table}
 WHERE collection = %(collection)s
   AND source_path = %(source_path)s{pipeline_filter}
"""


UPSERT_SQL = upsert_sql("document_chunks")

DELETE_SOURCE_SQL = delete_sql("document_chunks")

MANIFEST_SQL = """
INSERT INTO ingestion_manifest (
    collection, manifest_path, content_hash, embedding_model,
    embedding_dimension, chunk_count
)
VALUES (
    %(collection)s, %(manifest_path)s, %(content_hash)s, %(embedding_model)s,
    %(embedding_dimension)s, %(chunk_count)s
)
ON CONFLICT (collection, manifest_path) DO UPDATE SET
    content_hash        = EXCLUDED.content_hash,
    embedding_model     = EXCLUDED.embedding_model,
    embedding_dimension = EXCLUDED.embedding_dimension,
    chunk_count         = EXCLUDED.chunk_count,
    indexed_at          = now()
"""

BATCH_SIZE = 200

SOURCE_EXISTS_SQL = """
SELECT 1
  FROM document_chunks
 WHERE source_path = ANY(%(source_paths)s)
   AND (%(collection)s::text IS NULL OR collection = %(collection)s)
 LIMIT 1
"""


def embedding_to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vec) + "]"


def load_file(path: Path) -> tuple[list[dict], dict | None]:
    """Return (chunk rows, manifest row) for one JSON file."""
    chunks = json.loads(path.read_text(encoding="utf-8"))
    if not chunks:
        return [], None

    rows = [
        {
            "collection": chunk["collection"],
            "chunk_id": chunk["chunk_id"],
            "manifest_path": chunk["manifest_path"],
            "source_path": chunk["source_path"],
            "source_name": chunk["source_name"],
            "chunk_index": chunk["chunk_index"],
            "token_count": chunk["token_count"],
            "header_path": chunk["header_path"],
            "header_text": chunk["header_text"],
            "content": chunk["content"],
            "metadata": json.dumps(chunk.get("metadata", {})),
            "embedding_model": chunk["embedding_model"],
            "embedding": embedding_to_pgvector(chunk["embedding"]),
        }
        for chunk in chunks
    ]

    # Hashing the chunk contents, not the file, so a re-embed with the same text
    # does not look like a change.
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk["content"].encode("utf-8"))

    manifest = {
        "collection": chunks[0]["collection"],
        "manifest_path": chunks[0]["manifest_path"],
        "content_hash": digest.hexdigest(),
        "embedding_model": chunks[0]["embedding_model"],
        "embedding_dimension": len(chunks[0]["embedding"]),
        "chunk_count": len(chunks),
    }
    return rows, manifest


def source_is_indexed(
    dsn: str, collection: str | None, source_path: str
) -> bool:
    """Whether this URL already has chunks in the index.

    The question the request path asks before doing any work. A URL that is
    already indexed is skipped outright: it is not fetched, not chunked, not
    embedded and not written. Re-reading a page that has not been re-read for a
    reason is the corpus sweep's job, and the sweep knows when a page is stale.
    Doing it here would mean every question that happens to surface a known link
    pays a fetch and an embed to arrive at rows that are already there.

    `collection=None` asks the question the docstring has always described:
    is this indexed *anywhere*. That is what the fallback needs, and asking it
    per collection instead is how one page ended up in the corpus twice, held
    as an internal document and as external evidence at the same time. A page
    the Vault already holds internally is not external evidence, whatever route
    surfaced it.

    Asks the database rather than the on-disk ledger, because the database is
    what retrieval reads. A ledger file can survive a dropped table, and then it
    would claim a document is indexed when nothing can retrieve it.

    Any spelling of the address counts (`url_spellings`): the trailing slash,
    http or https, a fragment or the host's case do not make it another page.
    """
    source_paths = url_spellings(source_path)

    def ask() -> bool:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                SOURCE_EXISTS_SQL,
                {"collection": collection, "source_paths": source_paths},
            )
            return cur.fetchone() is not None

    return with_retries(
        ask,
        description=f"index lookup for {source_path}",
        should_retry=is_transient_db,
    )


def load_file_into_db(path: Path, dsn: str) -> int:
    """Upsert one document's chunks and its manifest row in one transaction.

    The request path uses this instead of load_directory. Loading the directory
    re-sent every external document ever ingested on every question, which grew
    linearly with corpus size and reported a count that had nothing to do with
    the current request.

    Insert only. Only new documents reach here: service.py asks the index first
    and skips a URL that is already in it, so there is never a previous version
    of this document to displace.

    Both statements are idempotent (ON CONFLICT DO UPDATE keyed on the chunk id
    and the manifest path), so two runs that raced through the pipeline converge
    on the same rows rather than duplicating them.

    Whoever writes the refresh path cannot reuse this function as it stands, and
    the reason is worth stating rather than rediscovering. Re-indexing a changed
    document has to DELETE its existing rows inside this same transaction before
    inserting, because a shorter version produces fewer chunks with different
    ids and upserting alone would leave the surplus rows in the index forever.
    That delete must be scoped to one collection: the same URL can exist in the
    internal corpus too, and refreshing the external copy must not touch it.
    `git log` has the version that did this, removed when re-ingestion stopped
    happening on the request path.
    """
    rows, manifest = load_file(path)
    if manifest is None:
        print(f"  empty, skipping: {path.name}")
        return 0

    def write_once() -> None:
        # One transaction for the chunks and the manifest together. A failure
        # rolls back both, so the manifest never claims chunks that are absent,
        # and the retry starts from a clean state.
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            for start in range(0, len(rows), BATCH_SIZE):
                cur.executemany(UPSERT_SQL, rows[start : start + BATCH_SIZE])
            cur.execute(MANIFEST_SQL, manifest)
            conn.commit()

    with_retries(
        write_once,
        description=f"load {path.name}",
        should_retry=is_transient_db,
    )

    print(f"  loaded {len(rows)} chunk(s) from {path.name}")
    return len(rows)


def replace_file_into_db(
    path: Path, dsn: str, *, collection: str, source_path: str
) -> int:
    """Re-index a document that already exists: delete its rows, insert the new.

    The refresh path load_file_into_db describes and deliberately does not
    implement. Upserting alone is not enough. A document that got shorter
    produces fewer chunks with different ids, and the surplus rows from the
    previous version would stay in the index forever, retrievable and citable,
    describing a report that has been superseded.

    The delete is scoped to one collection because the same source_path can
    legitimately exist in another one, and refreshing this copy must not touch
    that one.

    Delete and insert share a transaction. Split across two, a failure between
    them leaves the document absent from the index while the inventory still
    claims it is present, and nothing would ever put it back: the next sync sees
    a matching content hash and skips.
    """
    rows, manifest = load_file(path)
    if manifest is None:
        # Nothing to insert. Deleting anyway would silently empty a document
        # because its chunk file failed to parse, so this leaves the existing
        # rows alone and reports that it wrote nothing.
        log.warning("empty chunk file, leaving the index untouched: %s", path.name)
        return 0

    def write_once() -> None:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                DELETE_SOURCE_SQL,
                {"collection": collection, "source_path": source_path},
            )
            for start in range(0, len(rows), BATCH_SIZE):
                cur.executemany(UPSERT_SQL, rows[start : start + BATCH_SIZE])
            cur.execute(MANIFEST_SQL, manifest)
            conn.commit()

    with_retries(
        write_once,
        description=f"replace {path.name}",
        should_retry=is_transient_db,
    )

    log.info("replaced %s with %d chunk(s)", source_path, len(rows))
    return len(rows)


def delete_source(dsn: str, collection: str, source_path: str) -> int:
    """Remove one document's chunks. Returns how many rows went.

    Used when a document stops being eligible, and by the tests. Deliberately
    not wired to anything that infers deletion from a failed fetch: a 5xx is not
    evidence that a document is gone (FR-25).
    """

    def run() -> int:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                DELETE_SOURCE_SQL,
                {"collection": collection, "source_path": source_path},
            )
            removed = cur.rowcount
            conn.commit()
            return removed

    return with_retries(
        run, description=f"delete {source_path}", should_retry=is_transient_db
    )


def load_directory(json_dir: Path, dsn: str) -> int:
    files = sorted(json_dir.glob("*.json"))
    if not files:
        print(f"No JSON files found in {json_dir}")
        return 0

    print(f"Found {len(files)} JSON files in {json_dir}")
    print(f"Connecting to {dsn.split('@')[-1]}...")

    total_inserted = 0
    start = time.monotonic()

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        batch: list[dict] = []
        manifests: list[dict] = []

        for index, filepath in enumerate(files, start=1):
            rows, manifest = load_file(filepath)
            if manifest is None:
                print(f"  empty, skipping: {filepath.name}")
                continue

            batch.extend(rows)
            manifests.append(manifest)

            if len(batch) >= BATCH_SIZE:
                cur.executemany(UPSERT_SQL, batch)
                total_inserted += len(batch)
                batch.clear()
                conn.commit()

            if index % 100 == 0:
                elapsed = time.monotonic() - start
                print(f"  {index}/{len(files)} files | {total_inserted} chunks | {elapsed:.1f}s")

        if batch:
            cur.executemany(UPSERT_SQL, batch)
            total_inserted += len(batch)

        cur.executemany(MANIFEST_SQL, manifests)
        conn.commit()

    elapsed = time.monotonic() - start
    print(
        f"Done: {total_inserted} chunks from {len(manifests)} files "
        f"in {elapsed:.1f}s"
    )
    return total_inserted


def main() -> None:
    parser = argparse.ArgumentParser(description="Load JSON embeddings into PostgreSQL")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="Directory with JSON files")
    parser.add_argument("--dsn", default=None, help="PostgreSQL connection string")
    args = parser.parse_args()

    dsn = args.dsn or os.environ.get("DATABASE_URL", DEFAULT_DSN)
    if load_directory(args.dir.resolve(), dsn) == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
