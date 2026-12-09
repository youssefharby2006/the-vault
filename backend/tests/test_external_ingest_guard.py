"""A page the Vault already holds internally is not external evidence.

The deep-search fallback asked whether a URL was already in `external_evidence`
before ingesting it, which is not the same question as whether it is already in
the index. One page got in twice as a result, held once as an internal document
and once as external evidence, twelve chunks each: retrieval returning the same
article twice, the two copies drifting apart as each is maintained by a
different pipeline, and a citation that could resolve to either.

Skipped when no database is reachable.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from ingestion_pipeline.load_embeddings import source_is_indexed

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.document_chunks')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(), reason="no PostgreSQL at TEST_DATABASE_URL"
)


@pytest.fixture
def indexed_page():
    """A URL with chunks in an internal collection, removed afterwards."""
    collection = f"guard_test_{uuid.uuid4().hex[:10]}"
    url = f"https://example.test/{uuid.uuid4().hex[:8]}"

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO document_chunks (
                collection, chunk_id, manifest_path, source_path, source_name,
                chunk_index, token_count, content, embedding_model, embedding
            )
            VALUES (%s, 'c1', 'm', %s, 'n', 0, 1, 'text', 'test',
                    array_fill(0.0::real, ARRAY[2560])::halfvec)
            """,
            (collection, url),
        )
        conn.commit()

    yield collection, url

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM document_chunks WHERE collection = %s", (collection,))
        conn.commit()


class TestCrossCollectionGuard:
    def test_a_page_indexed_internally_is_seen_from_anywhere(self, indexed_page):
        """The regression. collection=None is the question the fallback needs
        to ask, and asking it per collection is how the duplicate happened."""
        _, url = indexed_page
        assert source_is_indexed(DSN, None, url) is True

    def test_asking_about_the_wrong_collection_alone_misses_it(self, indexed_page):
        """Exactly the blind spot: external_evidence does not hold it, so a
        collection-scoped check says 'not indexed' about a page that is."""
        _, url = indexed_page
        assert source_is_indexed(DSN, "external_evidence", url) is False

    def test_the_collection_scoped_question_still_works(self, indexed_page):
        """Not removed, because the sweep's own callers still want it."""
        collection, url = indexed_page
        assert source_is_indexed(DSN, collection, url) is True

    def test_an_unknown_url_is_not_indexed(self, indexed_page):
        assert source_is_indexed(DSN, None, "https://example.test/never-seen") is False

    @pytest.mark.parametrize(
        "spelling",
        [
            "{url}/",
            "{http}",
            "{http}/",
            "{url}#pricing",
        ],
    )
    def test_another_spelling_of_the_same_page_is_indexed(self, indexed_page, spelling):
        """Stored under https without a slash, surfaced later another way.
        Each of these is the same page and must not be fetched again."""
        _, url = indexed_page
        http = url.replace("https://", "http://", 1)
        asked = spelling.format(url=url, http=http)
        assert source_is_indexed(DSN, None, asked) is True

    def test_a_different_query_is_a_different_page(self, indexed_page):
        """canonical_url keeps the query, so this must too."""
        _, url = indexed_page
        assert source_is_indexed(DSN, None, f"{url}?page=2") is False

    def test_the_fallback_asks_the_unscoped_question(self):
        """Pins the call site, not just the helper. A future edit that scopes
        this back to one collection reintroduces the duplicate silently."""
        import inspect

        from ingestion_pipeline import service

        source = inspect.getsource(service._run_stages)
        assert "source_is_indexed(dsn, None, document.url)" in source
