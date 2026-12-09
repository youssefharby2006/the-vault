"""Reference collection inside the poll: every visit, every place, and the sweep."""

from __future__ import annotations

import contextlib
import threading

import pytest

from attachments import config as attachments_config
from attachments.model import ReferenceDiff
from clickup import config, sync
from clickup.client import ClickUpStopped
from clickup.model import Comment, Task
from clickup.sync import SyncReport, sync_once
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState

from test_clickup_model import task_payload

SHEET = "https://docs.google.com/spreadsheets/d/abc"


def comment(text, cid="c1"):
    return Comment.parse({"id": cid, "comment_text": text, "user": {"username": "T"}, "date": "1"})


def closed_task(identifier="a", updated=200, description="x" * 600):
    return Task.parse(task_payload(id=identifier, url=f"https://app.clickup.com/t/{identifier}",
                                   date_updated=updated, markdown_description=description))


class FakeClient:
    def __init__(self, tasks, comments=None, comment_error=None, in_window=True):
        self._tasks = tasks
        self._comments = comments or {}
        self._comment_error = comment_error
        self._in_window = in_window
        self.comment_reads = []
        self.task_reads = []

    def finished_tasks_since(self, cursor_ms, *, limit=None, keep=None):
        if not self._in_window:
            return []
        return [t for t in self._tasks if t.date_updated > cursor_ms]

    def get_task(self, task_id):
        self.task_reads.append(task_id)
        return next(t for t in self._tasks if t.id == task_id)

    def comments_for(self, task_id):
        self.comment_reads.append(task_id)
        if self._comment_error is not None:
            raise self._comment_error
        return self._comments.get(task_id, [])

    def close(self):
        pass


@pytest.fixture
def harness(monkeypatch):
    calls = {"references": [], "known": [], "withdrawn": []}

    monkeypatch.setattr(attachments_config, "ENABLED", True)
    monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "MIN_COMMENT_CHARS", 0)
    monkeypatch.setattr(config, "require_credentials", lambda: None)

    monkeypatch.setattr(sync, "document_lock", lambda key: contextlib.nullcontext())
    monkeypatch.setattr(sync, "parent_name_for", lambda *a, **k: "")
    monkeypatch.setattr(sync, "_run_stages", lambda doc, **_: 1)
    monkeypatch.setattr(sync, "_run_comment_stages", lambda doc, **_: 2)
    monkeypatch.setattr(sync, "delete_comments", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "record", lambda **kw: None)
    monkeypatch.setattr(inventory, "forget", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "write_cursor", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
    monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "mark_checked", lambda *a, **k: None)

    def fake_sync(task, comments):
        calls["references"].append((task.id, comments))
        return ReferenceDiff(added=1)

    def fake_withdraw(task):
        calls["withdrawn"].append(task.id)
        return ReferenceDiff(removed=1)

    monkeypatch.setattr(sync, "sync_task_references", fake_sync)
    monkeypatch.setattr(sync, "withdraw_task_references", fake_withdraw)
    monkeypatch.setattr(sync.reference_store, "task_ids_known", lambda **k: calls["known"])
    return calls


class TestOnEveryVisit:
    def test_the_window_task_has_its_references_synced_with_its_thread(self, harness):
        task = closed_task()
        client = FakeClient([task], comments={"a": [comment(SHEET)]})
        report = sync_once(client)

        [(task_id, comments)] = harness["references"]
        assert task_id == "a" and [c.text for c in comments] == [SHEET]
        assert report.references_added == 1
        assert client.comment_reads == ["a"], "one read serves the comment index and the reference diff"

    def test_a_task_too_thin_to_be_a_document_still_has_references(self, harness, monkeypatch):
        monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 500)
        task = closed_task(description="short")
        sync_once(FakeClient([task]))
        assert [t for t, _ in harness["references"]] == ["a"]

    def test_unreadable_comments_sync_with_none_and_freeze_the_cursor(self, harness):
        task = closed_task()
        report = sync_once(FakeClient([task], comment_error=RuntimeError("503")))
        [(_, comments)] = harness["references"]
        assert comments is None, "a thread that could not be read must not read as empty"
        assert report.cursor_after == report.cursor_before

    def test_comments_are_still_read_for_their_links_when_comment_indexing_is_off(self, harness, monkeypatch):
        monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
        task = closed_task()
        client = FakeClient([task], comments={"a": [comment(SHEET)]})
        sync_once(client)
        [(_, comments)] = harness["references"]
        assert comments and client.comment_reads == ["a"]

    def test_a_task_outside_the_allowlist_has_its_references_withdrawn(self, harness, monkeypatch):
        """None written, and whatever it had marked removed: moved out of scope
        after it was indexed, its files stayed openable through /attachment."""
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"other-list"}))
        report = sync_once(FakeClient([closed_task()]))
        assert harness["references"] == []
        assert harness["withdrawn"] == ["a"]
        assert report.references_removed == 1

    def test_switched_off_touches_nothing(self, harness, monkeypatch):
        monkeypatch.setattr(attachments_config, "ENABLED", False)
        client = FakeClient([closed_task()], comments={"a": [comment(SHEET)]})
        sync_once(client)
        assert harness["references"] == []

    def test_a_store_failure_freezes_the_cursor_rather_than_passing_the_task(self, harness, monkeypatch):
        def boom(task, comments):
            raise RuntimeError("db down")

        monkeypatch.setattr(sync, "sync_task_references", boom)
        report = sync_once(FakeClient([closed_task()]))
        assert report.cursor_after == report.cursor_before
        assert any("could not sync references" in e for e in report.errors)


class TestTheSweep:
    def test_known_tasks_the_window_missed_are_re_read(self, harness):
        """Removing an attachment does not move date_updated, so the table is
        the only thing that knows which tasks to look at again."""
        task = closed_task(identifier="old", updated=5)
        harness["known"].append("old")
        client = FakeClient([task], comments={"old": [comment(SHEET)]}, in_window=False)

        report = sync_once(client)

        assert client.task_reads == ["old"]
        assert [t for t, _ in harness["references"]] == ["old"]
        assert report.references_rechecked == 1

    def test_a_task_the_window_already_visited_is_not_read_twice(self, harness):
        task = closed_task()
        harness["known"].append("a")
        client = FakeClient([task])
        sync_once(client)
        assert client.task_reads == ["a"], "once for the window, not again for the sweep"
        assert [t for t, _ in harness["references"]] == ["a"]

    def test_the_comment_sweep_carries_the_reference_diff_with_it(self, harness, monkeypatch):
        task = closed_task(identifier="thread", updated=5)
        state = DocumentState(collection=config.COMMENT_COLLECTION, source_path=f"{task.url}?comments=1",
                              document_key="k", content_hash="h", chunk_count=1,
                              metadata={"clickup_task_id": "thread"})
        monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [state])
        harness["known"].append("thread")
        client = FakeClient([task], comments={"thread": [comment(SHEET)]}, in_window=False)

        report = sync_once(client)

        assert client.task_reads == ["thread"], "the comment sweep read it; the reference sweep did not repeat it"
        assert [t for t, _ in harness["references"]] == ["thread"]
        assert report.references_rechecked == 0 and report.comments_rechecked == 1

    def test_a_task_that_cannot_be_read_keeps_its_rows(self, harness):
        harness["known"].append("missing")
        client = FakeClient([], in_window=False)  # get_task raises StopIteration
        report = sync_once(client)
        assert harness["references"] == [] and report.errors == []

    def test_a_shutdown_ends_the_sweep_between_tasks(self, harness):
        stop = threading.Event()
        harness["known"].extend(["one", "two"])
        tasks = [closed_task(identifier="one", updated=5), closed_task(identifier="two", updated=6)]

        class Stopping(FakeClient):
            def get_task(self, task_id):
                stop.set()
                return super().get_task(task_id)

        client = Stopping(tasks, in_window=False)
        sync.recheck_references(client, SyncReport(), stop=stop)

        assert client.task_reads == ["one"]

    def test_a_stop_while_waiting_on_clickup_ends_it(self, harness):
        harness["known"].extend(["one", "two"])

        class Waiting(FakeClient):
            def get_task(self, task_id):
                self.task_reads.append(task_id)
                raise ClickUpStopped("stopped while waiting to call ClickUp")

        client = Waiting([], in_window=False)
        sync.recheck_references(client, SyncReport(), stop=threading.Event())

        assert client.task_reads == ["one"], "a shutdown is not a task that could not be read"


def test_withdrawing_marks_every_live_reference_removed(monkeypatch):
    """An empty list with the thread counted as seen: nothing is kept."""
    seen = {}

    def sync_task(facts, references, *, comments_seen, **k):
        seen.update(task=facts.task_id, references=references, comments_seen=comments_seen)
        return ReferenceDiff(removed=2)

    monkeypatch.setattr(sync.reference_store, "sync_task", sync_task)

    diff = sync.withdraw_task_references(closed_task())

    assert seen == {"task": "a", "references": [], "comments_seen": True}
    assert diff.removed == 2
