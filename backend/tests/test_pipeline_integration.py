"""The whole pipeline, for real: auto-embed, Ollama and PostgreSQL.

This is the one that proves the decision the connector exists for. Everything
else is a fake somewhere.

    new       -> chunks land, inventory records the hash
    unchanged -> nothing runs at all
    changed   -> the old chunks are GONE, not merged with the new ones

That last line is the whole reason replace_file_into_db exists. A revised report
is usually shorter, which produces fewer chunks with different ids, and an upsert
alone would leave the surplus rows in the index forever, still retrievable and
still citable, describing a version that no longer exists.

Skipped unless PostgreSQL, Ollama and auto-embed are all present.

    docker compose up -d postgres
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/inventory.sql
    ollama serve
"""

from __future__ import annotations

import os
import shutil
import uuid

import psycopg
import pytest

from clickup import config as clickup_config
from clickup.model import VaultDocument
from clickup.sync import Outcome, ingest_document
from ingestion_pipeline import document as layout
from ingestion_pipeline import inventory

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434")


def _ready() -> str | None:
    if shutil.which("auto-embed") is None:
        return "auto-embed is not on PATH"
    try:
        import httpx

        httpx.get(f"{OLLAMA}/api/tags", timeout=3).raise_for_status()
    except Exception:
        return f"no Ollama at {OLLAMA}"
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.ingested_documents')")
            if cur.fetchone()[0] is None:
                return "inventory.sql has not been applied"
    except Exception:
        return "no PostgreSQL"
    return None


SKIP = _ready()
pytestmark = pytest.mark.skipif(SKIP is not None, reason=SKIP or "")


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Its own collection and its own directories, cleaned up afterwards."""
    collection = f"test_{uuid.uuid4().hex[:12]}"

    for name in ("FETCHED_DIR", "CHUNK_DIR", "EMBEDDED_DIR", "LEDGER_DIR", "LOCK_DIR"):
        target = tmp_path / name.lower()
        target.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(layout, name, target)

    monkeypatch.setattr(clickup_config, "COLLECTION", collection)
    monkeypatch.setenv("DATABASE_URL", DSN)

    yield collection

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM internal_document_chunks WHERE collection = %s", (collection,))
        cur.execute("DELETE FROM ingested_documents WHERE collection = %s", (collection,))
        conn.commit()


def report(body: str) -> VaultDocument:
    return VaultDocument(
        key="clickup_post-campaign-report_868jzjurj_description",
        source_url="https://app.clickup.com/t/868jzjurj",
        title="Produce Post-Campaign Report",
        markdown=body,
        task_id="868jzjurj",
        kind="description",
    )


LONG = """# Produce Post-Campaign Report

Project: REE Medical | Ongoing Support Retainer
Source: https://app.clickup.com/t/868jzjurj

## Objective

Produce the post-campaign performance report for the final send in the series.

## Requirements

Pull every performance metric from the portal seven days after the send, then
complete the reporting template with all of them. Compare this send against all
prior sends in the series and note where the differences are material.

## Campaign Summary

Cover all four emails together: total sent, total unique opens, total unique
clicks, total conversions, total unsubscribes and total spam reports.

## Full Funnel

Assess whether the engaged audience outperformed the re-engagement audience, and
document the impact of engagement-based segmentation against the baseline.

## Recommendations

Provide strategic recommendations for the next campaign series, with action
items, owners and due dates against each one.
"""

SHORT = """# Produce Post-Campaign Report

Project: REE Medical | Ongoing Support Retainer
Source: https://app.clickup.com/t/868jzjurj

## Superseded

This report was withdrawn and replaced by the quarterly summary.
"""


def chunks_in(collection: str, source_path: str) -> list[str]:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT chunk_id FROM internal_document_chunks "
            " WHERE collection = %s AND source_path = %s ORDER BY chunk_index",
            (collection, source_path),
        )
        return [row[0] for row in cur.fetchall()]


class TestEndToEnd:
    def test_the_full_lifecycle(self, sandbox):
        collection = sandbox
        document = report(LONG)

        # --- new -------------------------------------------------------------
        outcome, count = ingest_document(document)
        assert outcome is Outcome.INSERTED
        assert count > 0

        first_chunks = chunks_in(collection, document.source_path)
        assert len(first_chunks) == count

        state = inventory.lookup(collection, document.source_path, url=DSN)
        assert state.content_hash == document.content_hash
        assert state.chunk_count == count

        # --- unchanged -------------------------------------------------------
        outcome, count = ingest_document(report(LONG))
        assert outcome is Outcome.UNCHANGED
        assert count == 0
        assert chunks_in(collection, document.source_path) == first_chunks

        # --- changed, and shorter --------------------------------------------
        revised = report(SHORT)
        outcome, count = ingest_document(revised)
        assert outcome is Outcome.REPLACED
        assert count > 0

        second_chunks = chunks_in(collection, revised.source_path)
        assert len(second_chunks) == count

        # The point of the whole exercise: nothing from the long version is
        # still in the index. An upsert alone would have left the surplus.
        orphaned = set(first_chunks) - set(second_chunks)
        if orphaned:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM internal_document_chunks "
                    " WHERE collection = %s AND chunk_id = ANY(%s)",
                    (collection, list(orphaned)),
                )
                assert cur.fetchone()[0] == 0, (
                    f"{len(orphaned)} chunk(s) from the superseded version are "
                    "still in the index"
                )

        assert len(second_chunks) < len(first_chunks), (
            "the revision is shorter, so it must produce fewer chunks for this "
            "test to be testing anything"
        )

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM internal_document_chunks "
                " WHERE collection = %s AND content LIKE %s",
                (collection, "%engagement-based segmentation%"),
            )
            assert cur.fetchone()[0] == 0, "text from the superseded version survived"

        # The inventory tracked the replacement rather than the original.
        state = inventory.lookup(collection, revised.source_path, url=DSN)
        assert state.content_hash == revised.content_hash
        assert state.chunk_count == count

    def test_citations_resolve_to_the_task(self, sandbox):
        """FR-6: a citation has to reach a page a consultant can open. The
        download URL expires in minutes, so source_path must be the task."""
        collection = sandbox
        document = report(LONG)
        ingest_document(document)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT source_path, source_name FROM internal_document_chunks "
                " WHERE collection = %s",
                (collection,),
            )
            rows = cur.fetchall()

        assert rows
        for source_path, source_name in rows:
            assert source_path == "https://app.clickup.com/t/868jzjurj"
            # source_name is part of the generated tsvector, so it earns its
            # place by being words rather than an opaque id.
            assert "post-campaign-report" in source_name

    def test_the_chunks_are_searchable_both_ways(self, sandbox):
        """Dense and lexical, the two halves hybrid retrieval fuses."""
        collection = sandbox
        ingest_document(report(LONG))

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM internal_document_chunks "
                " WHERE collection = %s "
                "   AND search_vector @@ websearch_to_tsquery('english', 'segmentation')",
                (collection,),
            )
            assert cur.fetchone()[0] > 0, "lexical index did not pick the document up"

            cur.execute(
                "SELECT count(*) FROM internal_document_chunks "
                " WHERE collection = %s AND embedding IS NOT NULL",
                (collection,),
            )
            assert cur.fetchone()[0] > 0, "no embeddings were written"
