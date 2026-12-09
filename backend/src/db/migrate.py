"""Apply every schema file, in order, before the API starts serving.

The reason this exists: PostgreSQL's `docker-entrypoint-initdb.d` runs **only
when the data volume is created**. Every deployment that already had a database
before `auth.sql` and `conversations.sql` were written therefore starts with no
`users` table, and the symptom is that signing in returns 503 with a stack trace
about a missing relation. Documenting the manual step was not enough; this makes
`docker compose up` correct on a volume of any age.

What it applies. Always inventory.sql, attachments.sql, auth.sql and
conversations.sql, none of which needs an extension. comments.sql and
internal_document_chunks.sql only when `document_chunks` exists, because they
need pgvector. The document schema upgrades the shared ClickUp/Notion table in
place and preserves the legacy move out of the corpus. chunks.sql itself stays
with initdb. See SCHEMA_FILES for why.

Safe to run on every start because every file is idempotent: `CREATE TABLE IF
NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `CREATE OR REPLACE FUNCTION`,
`ADD COLUMN IF NOT EXISTS` for columns added after a table was first created,
and a guarded `DO` block for each change that clause cannot express: the type
and foreign key of `conversations.user_id` (conversations.sql) and the status
CHECK constraint on `ingested_documents` (inventory.sql).

Order is not cosmetic. `conversations` references `users(id)`, so auth.sql has
to have run first.

Run by entrypoint.sh, and usable by hand from the backend directory:

    python -m src.db.migrate
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

import psycopg

log = logging.getLogger(__name__)

SCHEMA_DIR = Path(__file__).parent

# In dependency order: `conversations` references `users(id)`. inventory.sql
# references nothing, and carries the freshness columns the weekend refresh
# needs, which is why it is applied on every boot rather than only when a
# volume is created.
#
# chunks.sql is deliberately not here. It is the corpus schema, it was applied
# by initdb on every database that exists, and it is the one file that needs the
# pgvector extension. Re-running it on every boot would add a startup failure
# mode (a Postgres without pgvector) in exchange for nothing, since the tables
# it creates are never the ones missing. A database with no `document_chunks`
# has a different and more obvious problem, and README step 4 covers it.
# attachments.sql needs no extension either: it is the reference table the
# ClickUp poll fills and `/attachment` reads, and a database that predates it
# should gain it on the next boot rather than on the next volume.
SCHEMA_FILES = ("inventory.sql", "attachments.sql", "auth.sql", "conversations.sql")

# The two side tables need pgvector, which is why they were left to initdb.
# A database that already holds document_chunks has pgvector by definition, so
# on such a database they are applied here too, and a volume that predates
# them gains them on the next boot instead of on the next volume.
# internal_document_chunks.sql also carries the one-time move of ClickUp chunks out of
# document_chunks, which is idempotent.
VECTOR_SCHEMA_FILES = ("comments.sql", "internal_document_chunks.sql")

DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"


def _sql(path: Path) -> str:
    """The file's contents, with psql's own meta-commands stripped.

    `\\set ON_ERROR_STOP on` is an instruction to psql, not SQL, and the server
    rejects it. It stays in the files because applying them with psql by hand is
    still the documented path and there it does something useful.
    """
    return "\n".join(
        line
        for line in path.read_text().splitlines()
        if not line.lstrip().startswith("\\")
    )


def _connect(dsn: str, *, attempts: int = 10, delay: float = 1.5) -> psycopg.Connection:
    """Wait for the database to accept connections.

    Compose already waits for the health check, so this is for the deployments
    that do not: a container that dies because it started two seconds early is
    a bad first impression and an easy one to avoid.
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return psycopg.connect(dsn, connect_timeout=5)
        except psycopg.OperationalError as exc:
            last = exc
            log.warning(
                "Database not ready (attempt %d/%d): %s", attempt, attempts, exc
            )
            time.sleep(delay)

    raise RuntimeError(f"Could not reach the database at startup: {last}")


def _apply(conn: psycopg.Connection, names: tuple[str, ...]) -> None:
    """Apply each named file and commit it, skipping one that is missing.

    Each file is executed as one statement string rather than split on
    semicolons: conversations.sql and inventory.sql contain `DO $$ ... $$`
    blocks whose bodies have semicolons in them, and any splitter naive enough
    to be worth writing would cut them in half.
    """
    for name in names:
        path = SCHEMA_DIR / name
        if not path.exists():
            log.warning("Schema file %s is missing, skipping", name)
            continue

        with conn.cursor() as cur:
            cur.execute(_sql(path))  # type: ignore[arg-type]
        conn.commit()
        log.info("Applied %s", name)


def apply_schema(dsn: str | None = None) -> None:
    """Apply every schema file. Raises if one fails.

    Raising is deliberate. A backend that serves requests against a schema it
    could not apply fails later, in front of a person, with an error that looks
    like a bug in the product rather than a missing migration.
    """
    dsn = dsn or os.environ.get("DATABASE_URL", DEFAULT_DSN)

    with _connect(dsn) as conn:
        _apply(conn, SCHEMA_FILES)

        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.document_chunks')")
            has_corpus = cur.fetchone()[0] is not None

        if not has_corpus:
            log.warning(
                "No document_chunks table, so pgvector cannot be assumed: "
                "skipping %s", ", ".join(VECTOR_SCHEMA_FILES)
            )
            return

        _apply(conn, VECTOR_SCHEMA_FILES)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout
    )
    try:
        apply_schema()
    except Exception as exc:
        log.error("Schema could not be applied: %s", exc)
        return 1

    log.info("Schema is up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
