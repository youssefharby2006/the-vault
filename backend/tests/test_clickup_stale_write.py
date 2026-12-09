"""An older read of a task never replaces a newer write.

Found by a live concurrency run on 2026-09-14: a poll that read a task, then
spent minutes embedding its comments, reached the document lock after a faster
poll had stored a newer edit, and replaced it with the older text. The cursor
had already passed the task, so nothing re-listed it. The comment thread was
written with no lock at all.

No database and no Ollama: the stages, the lock and the inventory are replaced.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from clickup import config, sync


def document(date_updated=100, content_hash="new"):
    return SimpleNamespace(
        source_path="https://app.clickup.com/t/abc123",
        source_url="https://app.clickup.com/t/abc123",
        content_hash=content_hash,
        key="clickup_task_abc123",
        title="Task",
        markdown="text",
        comment_count=2,
        metadata={"clickup_date_updated": date_updated},
    )


def stored(content_hash="old", date_updated=100):
    return SimpleNamespace(content_hash=content_hash, metadata={"clickup_date_updated": date_updated})


@pytest.fixture
def events(monkeypatch):
    log: list[str] = []

    @contextmanager
    def lock(key):
        log.append("lock")
        yield
        log.append("unlock")

    monkeypatch.setattr(sync, "document_lock", lock)
    monkeypatch.setattr(sync, "_run_stages", lambda doc, stop=None: log.append("write") or 1)
    monkeypatch.setattr(sync, "_run_comment_stages", lambda doc, stop=None: log.append("write") or 1)
    monkeypatch.setattr(sync, "_record", lambda *a, **k: log.append("record"))
    return log


def lookups(monkeypatch, *answers):
    queue = list(answers)
    monkeypatch.setattr(sync.inventory, "lookup", lambda *a, **k: queue.pop(0))


class TestTheDocumentPath:
    def test_a_newer_version_stored_meanwhile_is_not_replaced(self, events, monkeypatch):
        # Outside the lock nothing was stored; by the time the lock is held a
        # faster poll has stored a version read at a later date_updated.
        lookups(monkeypatch, None, stored(date_updated=200))

        outcome, chunks = sync.ingest_document(document(date_updated=100))

        assert outcome is sync.Outcome.UNCHANGED and chunks == 0
        assert "write" not in events

    def test_the_same_text_stored_meanwhile_is_not_written_twice(self, events, monkeypatch):
        lookups(monkeypatch, None, stored(content_hash="new"))

        assert sync.ingest_document(document())[0] is sync.Outcome.UNCHANGED
        assert "write" not in events

    def test_a_newer_read_still_replaces_an_older_one(self, events, monkeypatch):
        lookups(monkeypatch, stored(date_updated=100), stored(date_updated=100))

        assert sync.ingest_document(document(date_updated=200))[0] is sync.Outcome.REPLACED

    def test_the_row_is_recorded_before_the_lock_is_released(self, events, monkeypatch):
        lookups(monkeypatch, None, None)

        sync.ingest_document(document())

        assert events == ["lock", "write", "record", "unlock"]


class TestTheCommentThread:
    @pytest.fixture
    def thread(self, monkeypatch):
        monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 0)
        monkeypatch.setattr(sync, "list_is_allowed", lambda list_id: True)
        monkeypatch.setattr(sync, "parent_name_for", lambda *a, **k: "")
        task = SimpleNamespace(id="abc123", list_id="l1", is_finished=True, is_indexable=True)
        return task

    def ingest(self, monkeypatch, task, doc):
        monkeypatch.setattr(sync, "comment_document", lambda *a, **k: doc)
        report = sync.SyncReport()
        settled = sync.ingest_comments(task, client=None, report=report, comments=[])
        return settled, report

    def test_it_is_written_under_the_lock_and_recorded_before_release(
        self, events, monkeypatch, thread
    ):
        lookups(monkeypatch, None, None)

        settled, report = self.ingest(monkeypatch, thread, document())

        assert settled and report.comments_written == 1
        assert events == ["lock", "write", "record", "unlock"]

    def test_an_older_thread_never_replaces_a_newer_one(self, events, monkeypatch, thread):
        lookups(monkeypatch, None, stored(date_updated=200))

        settled, report = self.ingest(monkeypatch, thread, document(date_updated=100))

        assert settled and "write" not in events
        assert report.comments_unchanged == 1

    def test_a_busy_thread_is_retried_next_poll(self, monkeypatch, thread):
        @contextmanager
        def busy(key):
            raise sync.DocumentBusy(key)
            yield

        monkeypatch.setattr(sync, "document_lock", busy)
        lookups(monkeypatch, None)

        settled, report = self.ingest(monkeypatch, thread, document())

        assert settled is False and report.errors == []
