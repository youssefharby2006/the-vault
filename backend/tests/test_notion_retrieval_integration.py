"""`/notion` and `/clickup` share one table and must never see each other's rows.

Against a real PostgreSQL, skipped without one. The embedder is faked; what
is exercised is the collection filter and the page-prefix narrowing.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)
DIMENSIONS = 2560


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.internal_document_chunks')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not database_is_up(), reason="no PostgreSQL with internal_document_chunks at TEST_DATABASE_URL")


class FakeEmbedder:
    def embed_text(self, *, text: str) -> str:
        return "[" + ",".join(["0.01"] * DIMENSIONS) + "]"


def add_chunk(collection: str, *, path: str, content: str, source_pipeline="notion"):
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO internal_document_chunks (collection, chunk_id, manifest_path, source_path, source_name,
               chunk_index, token_count, content, embedding_model, embedding, source_pipeline)
               VALUES (%s, %s, 'm.json', %s, 'page', 0, 5, %s, 'fake', array_fill(0.01::real, ARRAY[%s])::halfvec, %s)""",
            (collection, uuid.uuid4().hex, path, content, DIMENSIONS, source_pipeline),
        )
        conn.commit()


@pytest.fixture
def collections(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    notion = f"notion_test_{uuid.uuid4().hex[:8]}"
    clickup = f"clickup_test_{uuid.uuid4().hex[:8]}"
    yield notion, clickup
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM internal_document_chunks WHERE collection IN (%s, %s)", (notion, clickup))
        conn.commit()


def test_each_collection_sees_only_its_own_rows_and_a_page_narrows_to_its_files(collections):
    from retrieve.hybrid_retriever import HybridRetriever

    notion, clickup = collections
    page = "https://www.notion.so/" + "3" * 32
    add_chunk(notion, path=page, content="rollback window is 48 hours")
    add_chunk(notion, path=f"{page}?file=blk1", content="rollback appendix from the pdf")
    add_chunk(notion, path="https://www.notion.so/" + "4" * 32, content="rollback for another page")
    add_chunk(clickup, path="https://app.clickup.com/t/868j1zcc7", content="rollback on a clickup task", source_pipeline="clickup")

    notion_retriever = HybridRetriever(table="notion", embedder=FakeEmbedder(), expand_queries=False, collection=notion)
    clickup_retriever = HybridRetriever(table="clickup", embedder=FakeEmbedder(), expand_queries=False, collection=clickup)
    try:
        everything = notion_retriever.retrieve("rollback", top_k=10)
        assert {c.source for c in everything} == {page, f"{page}?file=blk1", "https://www.notion.so/" + "4" * 32}

        narrowed = notion_retriever.retrieve("rollback", top_k=10, source_prefix=page)
        assert {c.source for c in narrowed} == {page, f"{page}?file=blk1"}

        clickup_only = clickup_retriever.retrieve("rollback", top_k=10)
        assert {c.source for c in clickup_only} == {"https://app.clickup.com/t/868j1zcc7"}
    finally:
        notion_retriever.close()
        clickup_retriever.close()
