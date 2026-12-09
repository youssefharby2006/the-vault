"""External evidence has to be reachable by the weekend sweep.

The deep-search fallback wrote chunks into `document_chunks` and a JSON ledger
onto disk, and nothing into `ingested_documents`. The sweep iterates that table,
so every externally ingested page was retrievable and permanently unmaintained:
it would sit at whatever the page said on the day one question surfaced it, and
no run would ever look at it again. The routing for refreshing external pages
already existed and could not fire, because there was nothing to iterate.

Skipped when no database is reachable.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from ingestion_pipeline import service
from ingestion_pipeline.document import content_hash
from ingestion_pipeline.embed import COLLECTION
from refresh.fetch import content_digest
from refresh import sweep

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
    not database_is_up(), reason="no PostgreSQL at TEST_DATABASE_URL"
)


@pytest.fixture
def ingested_page(monkeypatch, tmp_path):
    """One document through `_run_stages` with the expensive stages stubbed.

    Everything network- or Ollama-bound is replaced; `inventory.record` is left
    real, because whether it is reached is the whole question.
    """
    url = f"https://example.test/{uuid.uuid4().hex[:10]}"
    page = tmp_path / "page.md"
    page.write_text("---\nsource_url: x\n---\nbody text\n", encoding="utf-8")

    monkeypatch.setattr(service, "source_is_indexed", lambda *a, **k: False)
    monkeypatch.setattr(service, "scrape_url", lambda *a, **k: page)
    monkeypatch.setattr(service, "page_body", lambda *a, **k: "body text")
    monkeypatch.setattr(service, "chunk_file", lambda *a, **k: page)
    monkeypatch.setattr(service, "embed_chunk_file", lambda *a, **k: page)
    monkeypatch.setattr(service, "load_file_into_db", lambda *a, **k: 7)
    monkeypatch.setattr(service, "write_ledger", lambda *a, **k: None)
    monkeypatch.setattr(service, "_reusable_embeddings", lambda *a, **k: page)

    document = service.ExternalDocument(url=url, title="a page")
    written = service._run_stages(document, DSN)

    yield url, written

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM ingested_documents WHERE collection=%s AND source_path=%s",
            (COLLECTION, url),
        )


def _row(url: str) -> dict | None:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT origin, sensitivity, content_hash, chunk_count, status
                 FROM ingested_documents WHERE collection=%s AND source_path=%s""",
            (COLLECTION, url),
        )
        row = cur.fetchone()
    if row is None:
        return None
    keys = ("origin", "sensitivity", "content_hash", "chunk_count", "status")
    return dict(zip(keys, row))


class TestExternalIngestRecordsInventory:
    def test_an_ingested_page_gets_an_inventory_row(self, ingested_page):
        url, written = ingested_page
        assert written == 7
        assert _row(url) is not None, "no inventory row: the sweep cannot see it"

    def test_the_origin_routes_the_refresh_back_through_this_pipeline(
        self, ingested_page
    ):
        """`sweep._to_markdown` picks its cleaner from `origin`. Anything else
        here sends an arbitrary web page through HubSpot's article extractor,
        which looks for a `#post-body` it will not find and returns nothing."""
        url, _ = ingested_page
        assert _row(url)["origin"] == sweep.EXTERNAL_ORIGIN

    def test_it_is_recorded_with_a_hash(self, ingested_page):
        """Recorded at ingest, not left for a weekend to prime.

        Both pipelines clean an arbitrary page with the same `_clean_markdown`
        and hash it with the same function, so the hash written here is the one
        the sweep computes for an unchanged page. A page is therefore
        change-detectable straight away, and the first sweep over it costs one
        fewer request.
        """
        url, _ = ingested_page
        assert _row(url)["content_hash"] == content_hash("body text")

    def test_the_hash_is_the_one_the_sweep_will_compute(self, ingested_page):
        """The two must agree or every externally ingested page re-embeds on its
        first sweep. They are one function now; this is what keeps them one."""
        url, _ = ingested_page
        assert _row(url)["content_hash"] == content_digest("body text")

    def test_the_hash_ignores_whitespace_class(self):
        """Same reason the sweep's does: a no-break space is not an edit."""
        assert content_hash("a\u00a0b") == content_hash("a b")

    def test_the_chunk_count_is_what_was_written(self, ingested_page):
        url, _ = ingested_page
        assert _row(url)["chunk_count"] == 7

    def test_the_sweep_now_picks_it_up(self, ingested_page):
        """The assertion the bug was really about."""
        url, _ = ingested_page
        found = sweep.candidates(COLLECTION, limit=500)
        assert url in {candidate.source_path for candidate in found}
