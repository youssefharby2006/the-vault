"""Give the corpus an inventory, so the sweep has something to sweep.

The HubSpot documents were bulk loaded from pre-computed embeddings. That path
writes `ingestion_manifest`, which is keyed on the chunk report's file path, and
never wrote `ingested_documents`, which is keyed on the document's own identity.
So 2,097 documents are retrievable and citable and completely invisible to any
freshness check: there is no row saying what they are or when they were last
seen.

Everything needed to build those rows is already in `document_chunks`, because
`source_path` for these documents *is* the URL. So this reads what is indexed
and writes the inventory to match. It invents nothing.

What it deliberately does not do is set a content hash. The chunks in the
database are the result of extraction, cleaning and chunking, so hashing them
would not equal hashing a page fetched tomorrow, and a fabricated hash would
make every document look changed on the first sweep and re-embed the entire
corpus. The rows are written unprimed instead, and the first sweep records the
real hash. See config.REINDEX_UNPRIMED for the trade that makes.

Idempotent: run it as often as you like.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Flat package layout under src/, same reason as refresh/__main__.py.
_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import psycopg  # noqa: E402
import psycopg.rows  # noqa: E402

from ingestion_pipeline import inventory  # noqa: E402

log = logging.getLogger(__name__)

# One statement. Reads the documents that have chunks but no inventory row, and
# writes one row each, deriving every column from what is already indexed.
BACKFILL_SQL = """
INSERT INTO ingested_documents (
    collection, source_path, document_key, source_url, title,
    content_hash, chunk_count, origin, sensitivity, metadata,
    first_seen, last_indexed
)
SELECT c.collection,
       c.source_path,
       c.source_path                              AS document_key,
       c.source_path                              AS source_url,
       min(c.source_name)                         AS title,
       ''                                         AS content_hash,
       count(*)                                   AS chunk_count,
       %(origin)s                                 AS origin,
       %(sensitivity)s                            AS sensitivity,
       jsonb_build_object('backfilled_from', 'document_chunks'),
       min(c.created_at),
       max(c.updated_at)
  FROM document_chunks c
 WHERE c.collection = %(collection)s
   AND c.source_path LIKE 'http%%'
   AND NOT EXISTS (
       SELECT 1 FROM ingested_documents i
        WHERE i.collection = c.collection
          AND i.source_path = c.source_path
   )
 GROUP BY c.collection, c.source_path
"""

# A document whose source_path is a local file path, not a URL, cannot be
# refreshed: there is nothing to send a conditional request to. Counted and
# reported rather than silently skipped, because it means part of the corpus is
# permanently stale and somebody should know which part.
UNREFRESHABLE_SQL = """
SELECT count(DISTINCT source_path) FROM document_chunks
 WHERE collection = %(collection)s AND source_path NOT LIKE 'http%%'
"""


def backfill(collection: str, *, origin: str = "", sensitivity: str = "internal") -> int:
    """Create the missing inventory rows for one collection. Returns how many."""
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            BACKFILL_SQL,
            {
                "collection": collection,
                "origin": origin or collection,
                "sensitivity": sensitivity,
            },
        )
        created = cur.rowcount
        conn.commit()

        cur.execute(UNREFRESHABLE_SQL, {"collection": collection})
        row = cur.fetchone()
        unrefreshable = int(row[0]) if row else 0

    if unrefreshable:
        log.warning(
            "%s: %d document(s) have a local path rather than a URL and cannot "
            "be refreshed. They will stay at whatever version was indexed.",
            collection,
            unrefreshable,
        )

    log.info("%s: created %d inventory row(s)", collection, created)
    return created


def status(collection: str) -> dict:
    """What the inventory knows about a collection, for a human to read."""
    with psycopg.connect(inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                """
                SELECT count(*)                                        AS documents,
                       count(*) FILTER (WHERE content_hash = '')       AS unprimed,
                       count(*) FILTER (WHERE status = 'soft_deleted') AS soft_deleted,
                       count(*) FILTER (WHERE last_checked IS NULL)    AS never_checked,
                       max(last_checked)                               AS last_checked
                  FROM ingested_documents
                 WHERE collection = %s
                """,
                (collection,),
            )
            return dict(cur.fetchone() or {})


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout
    )

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "collections",
        nargs="*",
        help="Collections to backfill. Defaults to every one with chunks.",
    )
    parser.add_argument("--origin", default="", help="origin column, defaults to the collection")
    parser.add_argument("--sensitivity", default="internal")
    arguments = parser.parse_args()

    collections = arguments.collections
    if not collections:
        with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
            cur.execute("SELECT DISTINCT collection FROM document_chunks ORDER BY 1")
            collections = [row[0] for row in cur.fetchall()]

    for collection in collections:
        backfill(collection, origin=arguments.origin, sensitivity=arguments.sensitivity)
        state = status(collection)
        print(
            f"  {collection}: {state.get('documents', 0)} document(s), "
            f"{state.get('unprimed', 0)} awaiting a first check"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
