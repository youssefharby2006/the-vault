"""A shutdown stops the weekend sweep in seconds.

The pass runs on a worker thread, which an asyncio cancel cannot reach. Before
this, every reload during the weekend window waited out the full 120-second
shutdown grace period, logged "Refresh sweep did not stop in time", and left
the thread running. These hold the pass to a stop it can see between
documents, and the scheduler to not writing off a day it did not finish.

Nothing here touches the database or the network: the pass's stages are
replaced, and the cursor lives in a dict.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime

import pytest

from refresh import config, schedule, sweep

SATURDAY = datetime(2026, 9, 5, 12, 0)


@pytest.fixture
def stages(monkeypatch):
    """A three-document pass whose stages are recorded, not run."""
    checked: list[object] = []
    hooks: dict[str, object] = {}

    monkeypatch.setattr(sweep, "candidates", lambda collection, limit: [object()] * 3)
    monkeypatch.setattr(sweep, "_sitemap_for", lambda collection: {})
    monkeypatch.setattr(sweep, "live_document_count", lambda collection: 100)
    monkeypatch.setattr(sweep, "_apply_deletions", lambda *a, **k: None)

    def refresh_document(candidate, report, pending, listing, *, stop=None):
        report.checked += 1
        checked.append(candidate)
        after = hooks.get("after_each")
        if after:
            after()

    monkeypatch.setattr(sweep, "refresh_document", refresh_document)
    return checked, hooks


class TestThePass:
    def test_a_stop_before_the_pass_checks_nothing(self, stages):
        checked, _ = stages
        stop = threading.Event()
        stop.set()
        report = sweep.refresh_collection("hubspot_docs", delay=0, stop=stop)
        assert checked == []
        assert report.stopped_early == "shutting down with 3 document(s) unchecked"

    def test_a_stop_mid_pass_finishes_the_document_then_stops(self, stages):
        checked, hooks = stages
        stop = threading.Event()
        hooks["after_each"] = stop.set
        report = sweep.refresh_collection("hubspot_docs", delay=0, stop=stop)
        assert len(checked) == 1
        assert report.stopped_early == "shutting down with 2 document(s) unchecked"

    def test_a_stop_cuts_the_pause_between_documents_short(self, stages):
        _, hooks = stages
        stop = threading.Event()
        hooks["after_each"] = stop.set
        started = time.monotonic()
        sweep.refresh_collection("hubspot_docs", delay=30, stop=stop)
        assert time.monotonic() - started < 5

    def test_without_a_stop_the_pass_runs_to_the_end(self, stages):
        checked, _ = stages
        report = sweep.refresh_collection("hubspot_docs", delay=0)
        assert len(checked) == 3 and report.stopped_early == ""

    def test_a_stop_skips_the_collections_not_yet_started(self, monkeypatch):
        started: list[str] = []

        def refresh_collection(collection, *, deadline=None, stop=None):
            started.append(collection)
            stop.set()
            return sweep.Report(collection=collection)

        monkeypatch.setattr(sweep, "refresh_collection", refresh_collection)
        reports = sweep.refresh_all(("hubspot_docs", "external_evidence"), stop=threading.Event())
        assert started == ["hubspot_docs"] and len(reports) == 1


class TestTheScheduler:
    def test_a_shutdown_reaches_the_pass_on_its_thread_and_leaves_the_day_open(
        self, monkeypatch
    ):
        cursor: dict[str, int] = {}
        monkeypatch.setattr(schedule.inventory, "read_cursor", lambda name, **k: cursor.get(name, 0))
        monkeypatch.setattr(
            schedule.inventory, "write_cursor",
            lambda name, position, **k: cursor.__setitem__(name, position),
        )
        purges: list[bool] = []
        monkeypatch.setattr(schedule.auth_cleanup, "purge", lambda: purges.append(True))

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return SATURDAY

        monkeypatch.setattr(schedule, "datetime", FrozenDatetime)

        seen: dict[str, bool] = {}

        def refresh_all(collections=None, *, deadline=None, stop=None):
            # On the worker thread, waiting for the shutdown the loop mirrors.
            seen["stopped"] = stop.wait(5)
            return [sweep.Report(collection="hubspot_docs")]

        monkeypatch.setattr(sweep, "refresh_all", refresh_all)

        async def main():
            stop = asyncio.Event()
            asyncio.get_running_loop().call_later(0.05, stop.set)
            # Returns promptly: a loop that ignored the stop would time out.
            await asyncio.wait_for(schedule.run_forever(stop), timeout=5)

        asyncio.run(main())

        assert seen["stopped"] is True, "the pass never saw the shutdown"
        assert cursor.get(config.CURSOR_NAME, 0) == 0, "an unfinished pass wrote the day off"
        assert purges == [], "a shutting-down process started more work"


class TestInsideOneDocument:
    """A long page is one embedding call per chunk, minutes on a busy CPU-bound
    Ollama; checking only between documents let one page outlast the whole
    shutdown grace period."""

    def test_embedding_stops_between_chunks_and_writes_nothing(self, monkeypatch, tmp_path):
        from ingestion_pipeline import embed

        stop = threading.Event()
        embedded: list[str] = []
        monkeypatch.setattr(
            embed, "parse_chunk_file",
            lambda path, collection: [{"content": f"chunk {n}"} for n in range(5)],
        )

        def embed_text(text, *a, **k):
            embedded.append(text)
            if len(embedded) == 2:
                stop.set()
            return [0.0] * embed.EXPECTED_DIMENSION

        monkeypatch.setattr(embed, "embed_text", embed_text)
        chunk_path = tmp_path / "page-chunks.txt"
        chunk_path.write_text("x")

        with pytest.raises(embed.EmbeddingStopped):
            embed.embed_chunk_file(chunk_path, output_dir=tmp_path / "out", stop=stop)

        assert embedded == ["chunk 0", "chunk 1"]
        assert not (tmp_path / "out" / "page.json").exists()

    def test_without_a_stop_every_chunk_is_embedded(self, monkeypatch, tmp_path):
        from ingestion_pipeline import embed

        monkeypatch.setattr(
            embed, "parse_chunk_file",
            lambda path, collection: [{"content": f"chunk {n}"} for n in range(3)],
        )
        monkeypatch.setattr(embed, "embed_text", lambda text, *a, **k: [0.0] * embed.EXPECTED_DIMENSION)
        chunk_path = tmp_path / "page-chunks.txt"
        chunk_path.write_text("x")

        assert embed.embed_chunk_file(chunk_path, output_dir=tmp_path / "out") is not None

    def test_a_document_stopped_mid_embed_is_not_a_failure(self, monkeypatch):
        from ingestion_pipeline.embed import EmbeddingStopped

        failures: list[str] = []
        monkeypatch.setattr(sweep, "document_lock", lambda path: _NoLock())
        monkeypatch.setattr(sweep, "_record_failure", lambda candidate, detail: failures.append(detail))

        def refresh_locked(candidate, report, pending, listing, *, stop=None):
            raise EmbeddingStopped("stopped at chunk 3/21")

        monkeypatch.setattr(sweep, "_refresh_locked", refresh_locked)

        class Candidate:
            source_path = source_url = "https://knowledge.hubspot.com/x"

        report = sweep.Report(collection="hubspot_docs")
        sweep.refresh_document(Candidate(), report, [], stop=threading.Event())

        assert report.failed == 0 and report.errors == []
        assert failures == [], "a shutdown must not read as an outage on the row"


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
