"""Two ways a page used to get stuck, found by a stress run on 2026-09-14.

A run that died between committing the chunks and writing the inventory row
left a page retrievable, skipped by every later request, and invisible to the
weekend sweep. And a half-written embeddings file was reused, failed, and was
reused again on every request after.

No network, no database, no Ollama: every stage is replaced and recorded.
"""

from __future__ import annotations

import pytest

from ingestion_pipeline import service
from ingestion_pipeline.document import ExternalDocument
from ingestion_pipeline.provenance import FETCHED

DOCUMENT = ExternalDocument(url="https://example.invalid/page", title="Page", provenance=FETCHED)


@pytest.fixture
def stages(monkeypatch, tmp_path):
    """Every stage replaced; `events` records the order they ran in."""
    events: list[tuple] = []
    page = tmp_path / "page.md"
    page.write_text("body")
    embedded = tmp_path / "embedded.json"
    embedded.write_text("[]")

    monkeypatch.setattr(service, "source_is_indexed", lambda *a, **k: False)
    monkeypatch.setattr(service, "scrape_url", lambda *a, **k: page)
    monkeypatch.setattr(service, "page_body", lambda *a, **k: "body text")
    monkeypatch.setattr(service, "write_ledger", lambda *a, **k: None)
    monkeypatch.setattr(service, "_reusable_embeddings", lambda *a, **k: None)
    monkeypatch.setattr(service, "chunk_file", lambda *a, **k: page)

    def embed(*a, **k):
        events.append(("embed",))
        embedded.write_text("[]")
        return embedded

    def record(**kwargs):
        events.append(("record", kwargs["content_hash"], kwargs["chunk_count"]))

    monkeypatch.setattr(service, "embed_chunk_file", embed)
    monkeypatch.setattr(service.inventory, "record", record)
    return events, embedded


class TestTheInventoryRowCannotGoMissing:
    def test_a_row_is_written_before_the_chunks_and_completed_after(
        self, stages, monkeypatch
    ):
        events, _ = stages

        def load(*a, **k):
            events.append(("load",))
            return 3

        monkeypatch.setattr(service, "load_file_into_db", load)

        assert service._run_stages(DOCUMENT, "dsn") == 3
        kinds = [e[0] for e in events]
        assert kinds == ["embed", "record", "load", "record"]
        assert events[1][1:] == ("", 0), "the first row carries no hash, so the sweep primes it"
        assert events[3][2] == 3 and events[3][1], "the second carries the real hash and count"

    def test_a_crash_while_loading_still_leaves_a_row(self, stages, monkeypatch):
        events, _ = stages

        def crash(*a, **k):
            raise SystemExit("the process died here")

        monkeypatch.setattr(service, "load_file_into_db", crash)

        with pytest.raises(SystemExit):
            service._run_stages(DOCUMENT, "dsn")
        assert ("record", "", 0) in events


class TestACorruptCacheIsRebuilt:
    def test_a_reused_file_that_does_not_load_is_embedded_again(
        self, stages, monkeypatch
    ):
        events, embedded = stages
        embedded.write_text('{"trunc')
        monkeypatch.setattr(service, "_reusable_embeddings", lambda *a, **k: embedded)
        answers = [ValueError("Expecting value"), 4]

        def load(*a, **k):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(service, "load_file_into_db", load)

        assert service._run_stages(DOCUMENT, "dsn") == 4
        assert [e[0] for e in events].count("embed") == 1

    def test_a_fresh_file_that_does_not_load_is_not_retried(self, stages, monkeypatch):
        """Embedding again would produce the same file; that is a real failure."""
        events, _ = stages

        def load(*a, **k):
            raise ValueError("bad shape")

        monkeypatch.setattr(service, "load_file_into_db", load)

        assert service._ingest_document(DOCUMENT, "dsn") == 0
        assert [e[0] for e in events].count("embed") == 1
