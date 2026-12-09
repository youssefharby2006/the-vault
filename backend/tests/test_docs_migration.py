"""Fresh installs and old-table upgrades in disposable PostgreSQL databases."""

from __future__ import annotations

import os
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from db.migrate import SCHEMA_DIR, _sql, apply_schema

DSN = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture
def database():
    if not DSN:
        pytest.skip("explicit TEST_DATABASE_URL required")
    name = f"vault_docs_migration_{uuid.uuid4().hex}"
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = make_conninfo(DSN, dbname=name)
    try:
        with psycopg.connect(dsn) as conn:
            conn.execute(_sql(SCHEMA_DIR / "chunks.sql"))
            conn.execute(_sql(SCHEMA_DIR / "inventory.sql"))
        yield dsn
    finally:
        with psycopg.connect(DSN, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def legacy_table(conn):
    conn.execute("CREATE TABLE clickup_chunks (LIKE document_chunks INCLUDING ALL)")
    conn.execute("""CREATE TRIGGER clickup_chunks_set_updated_at
                    BEFORE UPDATE ON clickup_chunks
                    FOR EACH ROW EXECUTE FUNCTION set_updated_at()""")


def insert_chunk(conn, table, collection, *, origin=None):
    conn.execute(
        sql.SQL("""INSERT INTO {} (
            collection, chunk_id, manifest_path, source_path, source_name,
            chunk_index, token_count, content, embedding_model, embedding,
            created_at, updated_at
        ) VALUES (%s, 'same-id', 'm', %s, 'Guide', 0, 2, 'onboarding guide', 'test',
                  array_fill(0.01::real, ARRAY[2560])::halfvec,
                  '2026-01-01'::timestamptz, '2026-02-01'::timestamptz)""").format(sql.Identifier(table)),
        (collection, f"https://example.test/{collection}"),
    )
    if origin:
        conn.execute(
            """INSERT INTO ingested_documents
                (collection, source_path, document_key, source_url, content_hash, origin)
                VALUES (%s, %s, 'key', %s, 'hash', %s)""",
            (collection, f"https://example.test/{collection}", f"https://example.test/{collection}", origin),
        )


def test_fresh_install_and_repeated_startup(database):
    apply_schema(database)
    apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT to_regclass('clickup_chunks')").fetchone() == (None,)
        assert conn.execute("SELECT count(*) FROM internal_document_chunks").fetchone() == (0,)
        columns = conn.execute("""SELECT is_nullable FROM information_schema.columns
            WHERE table_name = 'internal_document_chunks' AND column_name = 'source_pipeline'""").fetchone()
        assert columns == ("NO",)
        assert conn.execute("SELECT to_regclass('task_comments'), to_regclass('task_attachments')").fetchone() == (
            "task_comments", "task_attachments",
        )


def test_upgrade_preserves_rows_vectors_timestamps_and_custom_collections(database):
    with psycopg.connect(database) as conn:
        legacy_table(conn)
        insert_chunk(conn, "clickup_chunks", "clickup_internal")
        insert_chunk(conn, "clickup_chunks", "custom_notion", origin="notion")
        original = conn.execute("""SELECT collection, chunk_id, content, embedding::text,
                                  created_at, updated_at FROM clickup_chunks ORDER BY collection""").fetchall()
    apply_schema(database)
    apply_schema(database)
    with psycopg.connect(database) as conn:
        migrated = conn.execute("""SELECT collection, chunk_id, content, embedding::text,
                                  created_at, updated_at FROM internal_document_chunks ORDER BY collection""").fetchall()
        assert migrated == original
        assert conn.execute("SELECT source_pipeline FROM internal_document_chunks ORDER BY collection").fetchall() == [
            ("clickup",), ("notion",),
        ]
        assert conn.execute("SELECT to_regclass('clickup_chunks')").fetchone() == (None,)


@pytest.mark.parametrize("collection,origin", [("unknown", None), ("notion_internal", "clickup")])
def test_unknown_or_conflicting_provenance_rolls_back_rename(database, collection, origin):
    with psycopg.connect(database) as conn:
        legacy_table(conn)
        insert_chunk(conn, "clickup_chunks", collection, origin=origin)
    with pytest.raises(psycopg.errors.RaiseException, match="Unknown or conflicting"):
        apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM clickup_chunks").fetchone() == (1,)
        assert conn.execute("SELECT to_regclass('internal_document_chunks')").fetchone() == (None,)


def test_two_tables_are_refused_without_losing_either(database):
    apply_schema(database)
    with psycopg.connect(database) as conn:
        legacy_table(conn)
        insert_chunk(conn, "clickup_chunks", "clickup_internal")
    with pytest.raises(psycopg.errors.RaiseException, match="Both clickup_chunks"):
        apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM clickup_chunks").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM internal_document_chunks").fetchone() == (0,)


def test_original_corpus_move_supplies_provenance(database):
    with psycopg.connect(database) as conn:
        insert_chunk(conn, "document_chunks", "clickup_internal")
    apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT source_pipeline FROM internal_document_chunks").fetchall() == [("clickup",)]
        assert conn.execute("SELECT count(*) FROM document_chunks").fetchone() == (0,)


def test_conflicting_legacy_copy_is_not_silently_deleted(database):
    with psycopg.connect(database) as conn:
        insert_chunk(conn, "document_chunks", "clickup_internal")
    apply_schema(database)
    with psycopg.connect(database) as conn:
        insert_chunk(conn, "document_chunks", "clickup_internal")
        conn.execute("UPDATE document_chunks SET content = 'conflicting legacy content'")
    with pytest.raises(psycopg.errors.RaiseException, match="Conflicting legacy"):
        apply_schema(database)
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT content FROM document_chunks").fetchone() == ("conflicting legacy content",)
        assert conn.execute("SELECT content FROM internal_document_chunks").fetchone() == ("onboarding guide",)
