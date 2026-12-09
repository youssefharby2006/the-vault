"""Write embedded chunks into one of the side tables, and delete from it.

The pipeline upstream is shared: `store_markdown` writes the page,
`chunk_file` splits it, `embed_chunk_file` embeds it, and `load_file` turns
the JSON into rows. None of that knows where the rows land. This module is
the insert and the delete for the tables that are not `document_chunks`:
`task_comments` for threads and `internal_document_chunks` for documents.

A table name cannot be a bound parameter, so the caller picks a key from
TABLES and nothing else ever reaches the query text. The statements
themselves are load_embeddings' builders, so all three chunk tables are
written by one statement shape.

`ingestion_manifest` is deliberately not written here. That table records
the public corpus, and neither a comment thread nor a client task belongs in
it. The inventory row is the bookkeeping that matters for both, and the sync
writes that.

A NUL character is removed from every field before the insert. PostgreSQL
text and jsonb cannot hold one, and the error is a DataError, which is not
retried and fails the same bytes identically on every poll: the task never
settles, the cursor freezes on it, and the document is embedded again each
time only to be refused at the last step. A NUL in extracted text is an
artefact of the extractor, a PDF font with no Unicode map for instance, and
carries nothing a reader would miss.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import psycopg

from ingestion_pipeline.load_embeddings import (
    BATCH_SIZE,
    delete_sql,
    load_file,
    upsert_sql,
)
from ingestion_pipeline.retry import is_transient_db, with_retries

log = logging.getLogger(__name__)

TABLES = {
    "comments": "task_comments",
    "docs": "internal_document_chunks",
}

NUL = "\x00"


def _table(key: str) -> str:
    if key not in TABLES:
        raise ValueError(f"unknown table {key!r}; expected one of {sorted(TABLES)}")
    return TABLES[key]


def _without_nul(value: object) -> object:
    """`value` with every NUL removed, through lists and dicts, keys included."""
    if isinstance(value, str):
        return value.replace(NUL, "")
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    if isinstance(value, dict):
        return {_without_nul(key): _without_nul(item) for key, item in value.items()}
    return value


def _scrub(row: dict) -> tuple[dict, int]:
    """The row with no NUL in any field, and how many fields had one.

    `metadata` arrives as JSON text, where a NUL is the escape `\\u0000` rather
    than the character, and jsonb refuses that as well. Replacing inside the
    text could cut a literal backslash sequence in half, so it is parsed,
    cleaned and dumped again, and only when something was actually removed.
    """
    clean: dict = {}
    changed = 0
    for key, value in row.items():
        if key == "metadata":
            parsed = json.loads(value)
            cleaned = _without_nul(parsed)
            if cleaned != parsed:
                value = json.dumps(cleaned)
                changed += 1
        else:
            cleaned = _without_nul(value)
            if cleaned != value:
                value = cleaned
                changed += 1
        clean[key] = value
    return clean, changed


def _scope(table: str, collection: str, source_path: str, source_pipeline: str | None) -> dict:
    params = {"collection": collection, "source_path": source_path}
    if table == "docs":
        if source_pipeline not in {"clickup", "notion"}:
            raise ValueError("document writes and deletes require a known source_pipeline")
        params["source_pipeline"] = source_pipeline
    return params


def write_rows(
    path: Path, dsn: str, *, table: str, collection: str, source_path: str,
    source_pipeline: str | None = None,
) -> int:
    """Replace one source's chunks in `table` with the ones in `path`.

    Always a replace, never an append. A document or thread that changed
    produces a different set of chunks; inserting without deleting would leave
    the previous version's rows beside the new ones, and a question would
    retrieve the same text twice. Delete and insert share a transaction, so a
    failure between them cannot leave the source absent while the inventory
    still claims it.
    """
    name = _table(table)
    params = _scope(table, collection, source_path, source_pipeline)
    rows, _ = load_file(path)
    if not rows:
        # Nothing to insert. Deleting anyway would silently empty a source
        # because its chunk file failed to parse.
        log.warning("empty chunk file, leaving %s alone in %s", source_path, name)
        return 0

    scrubbed = [_scrub(row) for row in rows]
    rows = [row for row, _ in scrubbed]
    removed_nul = sum(changed for _, changed in scrubbed)
    if removed_nul:
        log.info("removed NUL from %d field(s) of %s", removed_nul, source_path)

    for row in rows:
        if row["collection"] != collection or row["source_path"] != source_path:
            raise ValueError("chunk file does not match the requested collection and source_path")
        if table == "docs":
            origin = json.loads(row["metadata"]).get("origin")
            if origin is not None and origin != source_pipeline:
                raise ValueError("chunk provenance does not match source_pipeline")
            row["source_pipeline"] = source_pipeline

    upsert = upsert_sql(name, with_pipeline=table == "docs")
    delete = delete_sql(name, with_pipeline=table == "docs")

    def write_once() -> None:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(delete, params)
            for start in range(0, len(rows), BATCH_SIZE):
                batch = rows[start : start + BATCH_SIZE]
                cur.executemany(upsert, batch)
                if table == "docs" and cur.rowcount != len(batch):
                    raise ValueError("chunk identity is already owned by another source document")
            conn.commit()

    with_retries(
        write_once,
        description=f"write {name} {path.name}",
        should_retry=is_transient_db,
    )

    log.info("wrote %d chunk(s) for %s into %s", len(rows), source_path, name)
    return len(rows)


def delete_rows(
    dsn: str, *, table: str, collection: str, source_path: str,
    source_pipeline: str | None = None,
) -> int:
    """Remove one source's chunks from `table`. Returns how many rows went."""
    name = _table(table)
    params = _scope(table, collection, source_path, source_pipeline)
    delete = delete_sql(name, with_pipeline=table == "docs")

    def run() -> int:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(delete, params)
            removed = cur.rowcount
            conn.commit()
            return removed

    return with_retries(
        run,
        description=f"delete from {name} {source_path}",
        should_retry=is_transient_db,
    )
