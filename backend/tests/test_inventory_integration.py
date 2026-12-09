"""The inventory and cursor against a real PostgreSQL.

Skipped when no database is reachable, so the unit suite still runs anywhere.
These are the parts that cannot be proven with a fake: the SQL itself, the
GREATEST monotonicity, and the collection-scoped delete that the replace path
depends on.

    docker compose up -d postgres
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/inventory.sql
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from ingestion_pipeline import inventory
from ingestion_pipeline.load_embeddings import delete_source

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.ingested_documents')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with inventory.sql applied at TEST_DATABASE_URL",
)


@pytest.fixture
def collection():
    """A collection nobody else is using, cleaned up afterwards."""
    name = f"test_{uuid.uuid4().hex[:12]}"
    yield name
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM ingested_documents WHERE collection = %s", (name,))
        cur.execute("DELETE FROM document_chunks WHERE collection = %s", (name,))
        cur.execute("DELETE FROM sync_cursors WHERE name LIKE %s", (f"{name}%",))
        conn.commit()


def record(collection: str, source_path: str, content_hash: str, **overrides) -> None:
    inventory.record(
        collection=collection,
        source_path=source_path,
        document_key=overrides.get("key", "k1"),
        source_url=source_path,
        title=overrides.get("title", "Report"),
        content_hash=content_hash,
        chunk_count=overrides.get("chunk_count", 3),
        origin="clickup",
        metadata=overrides.get("metadata", {"clickup_task_id": "868abc"}),
        url=DSN,
    )


class TestInventory:
    def test_an_unknown_document_returns_none(self, collection):
        assert inventory.lookup(collection, "clickup://nope", url=DSN) is None

    def test_a_recorded_document_comes_back(self, collection):
        record(collection, "clickup://t/1", "hash-a")
        state = inventory.lookup(collection, "clickup://t/1", url=DSN)
        assert state is not None
        assert state.content_hash == "hash-a"
        assert state.chunk_count == 3

    def test_recording_twice_updates_rather_than_duplicating(self, collection):
        record(collection, "clickup://t/1", "hash-a")
        record(collection, "clickup://t/1", "hash-b", chunk_count=7)

        state = inventory.lookup(collection, "clickup://t/1", url=DSN)
        assert state.content_hash == "hash-b"
        assert state.chunk_count == 7

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM ingested_documents WHERE collection = %s",
                (collection,),
            )
            assert cur.fetchone()[0] == 1

    def test_first_seen_survives_a_reindex(self, collection):
        """last_indexed moves, first_seen does not: FR-22 wants both."""
        record(collection, "clickup://t/1", "hash-a")
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT first_seen FROM ingested_documents WHERE collection = %s",
                (collection,),
            )
            original = cur.fetchone()[0]

        record(collection, "clickup://t/1", "hash-b")
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT first_seen, last_indexed FROM ingested_documents "
                "WHERE collection = %s",
                (collection,),
            )
            first_seen, last_indexed = cur.fetchone()

        assert first_seen == original
        assert last_indexed >= original

    def test_metadata_round_trips_as_jsonb(self, collection):
        record(collection, "clickup://t/1", "h", metadata={"clickup_task_id": "868xyz"})
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT metadata->>'clickup_task_id' FROM ingested_documents "
                "WHERE collection = %s",
                (collection,),
            )
            assert cur.fetchone()[0] == "868xyz"

    def test_two_collections_hold_the_same_path_independently(self, collection):
        """A URL can legitimately exist in the internal corpus and the external
        one. Refreshing one must not touch the other."""
        other = f"{collection}_b"
        record(collection, "clickup://t/1", "hash-a")
        record(other, "clickup://t/1", "hash-b")

        assert inventory.lookup(collection, "clickup://t/1", url=DSN).content_hash == "hash-a"
        assert inventory.lookup(other, "clickup://t/1", url=DSN).content_hash == "hash-b"

        inventory.forget(collection, "clickup://t/1", url=DSN)
        assert inventory.lookup(collection, "clickup://t/1", url=DSN) is None
        assert inventory.lookup(other, "clickup://t/1", url=DSN) is not None

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM ingested_documents WHERE collection = %s", (other,))
            conn.commit()


class TestCursor:
    def test_an_unseen_cursor_starts_at_zero(self, collection):
        assert inventory.read_cursor(f"{collection}_cur", url=DSN) == 0

    def test_a_written_cursor_comes_back(self, collection):
        name = f"{collection}_cur"
        inventory.write_cursor(name, 1787241056606, url=DSN)
        assert inventory.read_cursor(name, url=DSN) == 1787241056606

    def test_the_cursor_never_moves_backwards(self, collection):
        """GREATEST in the statement, not a read-compare-write two writers can
        interleave. A retry processing an older tail must not rewind."""
        name = f"{collection}_cur"
        inventory.write_cursor(name, 500, url=DSN)
        inventory.write_cursor(name, 200, url=DSN)
        assert inventory.read_cursor(name, url=DSN) == 500

    def test_it_does_move_forwards(self, collection):
        name = f"{collection}_cur"
        inventory.write_cursor(name, 500, url=DSN)
        inventory.write_cursor(name, 900, url=DSN)
        assert inventory.read_cursor(name, url=DSN) == 900


class TestTheRecheckQueries:
    """The three the ClickUp re-check and removal rely on. Every unit test fakes
    them, so without these the SQL only ever ran inside a live poll."""

    def test_documents_are_found_by_their_source_side_id(self, collection):
        record(collection, "clickup://t/1/a", "h1", metadata={"clickup_task_id": "868aaa"})
        record(collection, "clickup://t/1/b", "h2", metadata={"clickup_task_id": "868aaa"})
        record(collection, "clickup://t/2/a", "h3", metadata={"clickup_task_id": "868bbb"})

        found = inventory.documents_by_metadata(
            collection, "clickup_task_id", "868aaa", url=DSN
        )
        assert sorted(state.source_path for state in found) == [
            "clickup://t/1/a",
            "clickup://t/1/b",
        ]
        assert inventory.documents_by_metadata(
            collection, "clickup_task_id", "868zzz", url=DSN
        ) == []

    def test_the_never_checked_come_first_with_their_metadata(self, collection):
        record(collection, "clickup://t/1", "h1", metadata={"clickup_task_id": "868aaa"})
        record(collection, "clickup://t/2", "h2", metadata={"clickup_task_id": "868bbb"})
        inventory.mark_checked(collection, "clickup://t/1", url=DSN)

        stalest = inventory.least_recently_checked(collection, limit=1, url=DSN)
        assert [state.source_path for state in stalest] == ["clickup://t/2"]
        assert stalest[0].metadata == {"clickup_task_id": "868bbb"}

    def test_no_limit_means_every_row(self, collection):
        for n in range(3):
            record(collection, f"clickup://t/{n}", f"h{n}")
        assert len(inventory.least_recently_checked(collection, limit=None, url=DSN)) == 3
        assert len(inventory.least_recently_checked(collection, limit=0, url=DSN)) == 3

    def test_marking_checked_stamps_only_the_named_document(self, collection):
        record(collection, "clickup://t/1", "h1")
        record(collection, "clickup://t/2", "h2")
        inventory.mark_checked(collection, "clickup://t/1", url=DSN)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT source_path, last_checked IS NOT NULL FROM ingested_documents "
                " WHERE collection = %s ORDER BY source_path",
                (collection,),
            )
            assert cur.fetchall() == [("clickup://t/1", True), ("clickup://t/2", False)]


class TestScopedDelete:
    """What the replace path relies on: removing one document's chunks without
    touching the same path in another collection."""

    @staticmethod
    def insert_chunk(collection: str, source_path: str, chunk_id: str) -> None:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO document_chunks (
                    collection, chunk_id, manifest_path, source_path, source_name,
                    chunk_index, token_count, header_text, content,
                    embedding_model, embedding
                ) VALUES (%s, %s, 'm', %s, 'n', 0, 1, '', 'text', 'test',
                          %s::halfvec)
                """,
                (collection, chunk_id, source_path, "[" + ",".join(["0.1"] * 2560) + "]"),
            )
            conn.commit()

    def test_delete_removes_only_the_named_document(self, collection):
        self.insert_chunk(collection, "clickup://t/1", "c1")
        self.insert_chunk(collection, "clickup://t/1", "c2")
        self.insert_chunk(collection, "clickup://t/2", "c3")

        removed = delete_source(DSN, collection, "clickup://t/1")
        assert removed == 2

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT chunk_id FROM document_chunks WHERE collection = %s",
                (collection,),
            )
            assert [row[0] for row in cur.fetchall()] == ["c3"]

    def test_delete_does_not_cross_collections(self, collection):
        other = f"{collection}_b"
        self.insert_chunk(collection, "clickup://t/1", "c1")
        self.insert_chunk(other, "clickup://t/1", "c2")

        delete_source(DSN, collection, "clickup://t/1")

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM document_chunks WHERE collection = %s", (other,)
            )
            assert cur.fetchone()[0] == 1
            cur.execute("DELETE FROM document_chunks WHERE collection = %s", (other,))
            conn.commit()
