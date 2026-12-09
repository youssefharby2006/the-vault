"""The side-table loader takes a key, never a table name, and never a NUL."""

import json
import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest

from ingestion_pipeline import load_rows
from ingestion_pipeline.load_embeddings import (
    DELETE_SOURCE_SQL,
    UPSERT_SQL,
    delete_sql,
    upsert_sql,
)
from ingestion_pipeline.load_rows import TABLES, _table, write_rows

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def test_only_known_tables_reach_the_sql():
    assert _table("comments") == "task_comments"
    assert _table("docs") == "internal_document_chunks"
    with pytest.raises(ValueError, match="unknown table"):
        _table("document_chunks; DROP TABLE users")


def test_the_sql_names_the_chosen_table_and_nothing_else():
    assert "INSERT INTO internal_document_chunks" in upsert_sql(TABLES["docs"], with_pipeline=True)
    assert "DELETE FROM task_comments" in delete_sql(TABLES["comments"])


def test_the_corpus_and_the_side_tables_share_one_statement():
    """All three chunk tables have one shape. Two copies of the statement is
    how a column added to it reaches one writer and not the other."""
    assert upsert_sql("document_chunks") == UPSERT_SQL
    assert delete_sql("document_chunks") == DELETE_SOURCE_SQL


def embedded_file(tmp_path, *, collection="c", content, metadata, header="Report"):
    """One chunk as embed_chunk_file writes it. json.dumps escapes a NUL, and
    load_file's json.loads turns it back into the character."""
    chunk = {
        "collection": collection,
        "chunk_id": f"{collection}-0",
        "manifest_path": "m",
        "source_path": "clickup://t/1",
        "source_name": "report",
        "chunk_index": 0,
        "token_count": 3,
        "header_path": [header],
        "header_text": header,
        "content": content,
        "metadata": metadata,
        "embedding_model": "test",
        "embedding": [0.1] * 2560,
    }
    path = tmp_path / "doc.json"
    path.write_text(json.dumps([chunk]), encoding="utf-8")
    return path


class Recorder:
    """A connection and cursor in one that keeps every parameter it is sent."""

    def __init__(self):
        self.params = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.params.append(params)

    def executemany(self, sql, rows):
        self.params.extend(rows)
        self.rowcount = len(rows)

    def commit(self):
        pass


def holds_a_nul(value) -> bool:
    if isinstance(value, str):
        # The character, or its JSON escape inside the metadata text.
        return "\x00" in value or "\\u0000" in value
    if isinstance(value, dict):
        return any(holds_a_nul(k) or holds_a_nul(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(holds_a_nul(v) for v in value)
    return False


@pytest.fixture
def recorder(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(load_rows, "psycopg", SimpleNamespace(connect=lambda dsn: recorder))
    return recorder


class TestNul:
    """PostgreSQL text and jsonb refuse a NUL with a DataError that is never
    retried, so one NUL froze the ClickUp cursor on its task for good."""

    def test_no_nul_reaches_the_database(self, tmp_path, recorder):
        path = embedded_file(
            tmp_path,
            content="Q3 figures\x00 attached",
            metadata={"title": "Re\x00port", "nested": {"k\x00": ["a\x00b"]}},
            header="Sum\x00mary",
        )
        assert write_rows(
            path, "dsn", table="comments", collection="c", source_path="clickup://t/1"
        ) == 1

        assert recorder.params, "nothing was sent"
        assert not any(holds_a_nul(params) for params in recorder.params)

        row = recorder.params[-1]
        assert row["content"] == "Q3 figures attached"
        assert row["header_text"] == "Summary"
        assert row["header_path"] == ["Summary"]
        assert json.loads(row["metadata"]) == {"title": "Report", "nested": {"k": ["ab"]}}

    def test_a_clean_row_goes_through_untouched(self, tmp_path, recorder):
        path = embedded_file(tmp_path, content="plain text", metadata={"title": "R"})
        expected, _ = load_rows.load_file(path)

        write_rows(
            path, "dsn", table="docs", collection="c", source_path="clickup://t/1",
            source_pipeline="clickup",
        )

        assert recorder.params[-1] == {**expected[0], "source_pipeline": "clickup"}


@pytest.mark.parametrize("pipeline", [None, "unknown"])
def test_document_provenance_is_required_before_writing(tmp_path, recorder, pipeline):
    path = embedded_file(tmp_path, content="Guide", metadata={})
    with pytest.raises(ValueError, match="source_pipeline"):
        write_rows(
            path, "dsn", table="docs", collection="c", source_path="clickup://t/1",
            source_pipeline=pipeline,
        )
    assert recorder.params == []


@pytest.mark.parametrize("collection,source_path", [("wrong", "clickup://t/1"), ("c", "wrong")])
def test_misrouted_chunk_file_cannot_delete_existing_rows(tmp_path, recorder, collection, source_path):
    path = embedded_file(tmp_path, content="Guide", metadata={})
    with pytest.raises(ValueError, match="does not match"):
        write_rows(
            path, "dsn", table="docs", collection=collection, source_path=source_path,
            source_pipeline="clickup",
        )
    assert recorder.params == []


def test_conflicting_metadata_provenance_is_refused(tmp_path, recorder):
    path = embedded_file(tmp_path, content="Guide", metadata={"origin": "notion"})
    with pytest.raises(ValueError, match="provenance does not match"):
        write_rows(
            path, "dsn", table="docs", collection="c", source_path="clickup://t/1",
            source_pipeline="clickup",
        )
    assert recorder.params == []


def comments_table_exists() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.task_comments')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


@pytest.mark.skipif(
    not comments_table_exists(),
    reason="no PostgreSQL with comments.sql applied at TEST_DATABASE_URL",
)
def test_a_nul_in_the_text_still_lands_in_postgres(tmp_path):
    """Without the scrub this raises DataError, which is not retried, and the
    poll that called it would fail the same task on every pass."""
    collection = f"test_{uuid.uuid4().hex[:12]}"
    path = embedded_file(
        tmp_path,
        collection=collection,
        content="Q3 figures\x00 attached",
        metadata={"title": "Report\x00"},
    )
    try:
        assert write_rows(
            path, DSN, table="comments", collection=collection, source_path="clickup://t/1"
        ) == 1
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT content, metadata->>'title' FROM task_comments WHERE collection = %s",
                (collection,),
            )
            assert cur.fetchone() == ("Q3 figures attached", "Report")
    finally:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_comments WHERE collection = %s", (collection,))
            conn.commit()
