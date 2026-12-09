"""Comment ingestion inside the poll.

The two things that make this worth having, and would be silently missing if the
comment check hung off the document decision:

    a task whose description never changes can be commented on for weeks
    a task too thin to be a document can carry the whole discussion
"""

from __future__ import annotations

import contextlib
import threading

import pytest
from attachments.model import ReferenceDiff

from clickup import config, sync
from clickup.client import ClickUpStopped
from clickup.model import Comment, Task
from clickup.sync import SyncReport, sync_once
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState

from test_clickup_model import task_payload

LONG = ("The client confirmed on the call that the gating requirement is being "
        "withdrawn, so the download link should point at the file directly again. "
        "They asked us to leave the form unpublished rather than delete it.")


def comment(text=LONG, cid="c1", author="Tanya"):
    return Comment.parse({"id": cid, "comment_text": text,
                          "user": {"username": author}, "date": "1787230000000"})


def closed_task(identifier="a", updated=200, description="x" * 600):
    return Task.parse(task_payload(
        id=identifier,
        url=f"https://app.clickup.com/t/{identifier}",
        date_updated=updated,
        markdown_description=description,
    ))


class FakeClient:
    def __init__(self, tasks, comments=None, comment_error=None, in_window=True):
        self._tasks = tasks
        self._comments = comments or {}
        self._comment_error = comment_error
        # A task the window does not return but get_task still resolves: the
        # situation the re-check sweep exists for, since an edited comment does
        # not move date_updated.
        self._in_window = in_window

    def finished_tasks_since(self, cursor_ms, *, limit=None, keep=None):
        if not self._in_window:
            return []
        return [t for t in self._tasks if t.date_updated > cursor_ms][: limit or None]

    def get_task(self, task_id):
        return next(t for t in self._tasks if t.id == task_id)

    def comments_for(self, task_id):
        if self._comment_error is not None:
            raise self._comment_error
        return self._comments.get(task_id, [])

    def close(self):
        pass


@pytest.fixture
def harness(monkeypatch):
    """Stub the expensive stages; record what the decision asked for."""
    calls = {"comment_stages": [], "doc_stages": [], "recorded": [],
             "cursor": [], "deleted": [], "forgotten": []}

    monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 500)
    monkeypatch.setattr(config, "MIN_COMMENT_CHARS", 120)
    monkeypatch.setattr(config, "require_credentials", lambda: None)

    monkeypatch.setattr(sync, "document_lock", lambda key: contextlib.nullcontext())
    monkeypatch.setattr(sync, "parent_name_for", lambda *a, **k: "")
    monkeypatch.setattr(
        sync, "_run_stages",
        lambda doc, **_: (calls["doc_stages"].append(doc.key) or 1),
    )
    monkeypatch.setattr(
        sync, "_run_comment_stages",
        lambda doc, **_: (calls["comment_stages"].append(doc.source_path) or 2),
    )
    monkeypatch.setattr(sync, "delete_comments",
                        lambda dsn, coll, path: calls["deleted"].append(path))
    monkeypatch.setattr(inventory, "record", lambda **kw: calls["recorded"].append(kw))
    monkeypatch.setattr(inventory, "forget",
                        lambda coll, path, **k: calls["forgotten"].append(path))
    monkeypatch.setattr(inventory, "write_cursor",
                        lambda name, position, **k: calls["cursor"].append(position))
    monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
    monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "mark_checked", lambda *a, **k: None)
    # The reference diff and its sweep read the reference table; stubbed so
    # these stay unit tests. Reference behaviour has its own file.
    monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
    monkeypatch.setattr(sync, "withdraw_task_references", lambda task: ReferenceDiff())
    monkeypatch.setattr(sync.reference_store, "task_ids_known", lambda **k: [])
    return calls


def state_for(source_path, content_hash):
    return DocumentState(collection=config.COMMENT_COLLECTION, source_path=source_path,
                         document_key="k", content_hash=content_hash, chunk_count=2)


class TestIndependenceFromTheDocument:
    def test_comments_are_read_even_when_the_document_is_unchanged(
        self, monkeypatch, harness
    ):
        """The whole point. A task commented on for weeks never changes its own
        text, so a comment check that hung off the document hash would never
        look at it again."""
        task = closed_task()
        doc_path = task.url

        # The description is already indexed and byte-identical, so it will be
        # judged UNCHANGED. Only the thread is new.
        import clickup.documents as documents_module
        indexed = documents_module.description_document(task)
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, path, **k: (
                state_for(path, indexed.content_hash) if path == doc_path else None
            ),
        )

        report = sync_once(FakeClient([task], comments={"a": [comment()]}))

        assert report.unchanged == 1, "the description should not have been rebuilt"
        assert harness["doc_stages"] == []
        assert report.comments_written == 1, "the thread should still have been read"
        assert harness["comment_stages"] == [f"{task.url}?comments=1"]

    def test_comments_are_read_even_when_the_task_is_not_a_document(
        self, monkeypatch, harness
    ):
        """The thinnest tasks are often the ones whose knowledge is entirely in
        the comments. task_is_eligible turns them away, correctly, and the
        discussion still has to be indexed."""
        task = closed_task(description="Closed, see thread.")
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(FakeClient([task], comments={"a": [comment()]}))

        assert report.tasks_eligible == 0, "not a document"
        assert report.inserted == 0
        assert report.comments_written == 1, "but the discussion is still knowledge"


class TestThreadLifecycle:
    def test_an_unchanged_thread_does_no_work(self, monkeypatch, harness):
        task = closed_task()
        from clickup.comments import comment_document
        existing = comment_document(task, [comment()])

        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, path, **k: (
                state_for(path, existing.content_hash)
                if path.endswith("?comments=1") else None
            ),
        )

        report = sync_once(FakeClient([task], comments={"a": [comment()]}))

        assert report.comments_unchanged == 1
        assert report.comments_written == 0
        assert harness["comment_stages"] == []

    def test_a_changed_thread_is_rewritten(self, monkeypatch, harness):
        task = closed_task()
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, path, **k: (
                state_for(path, "stale") if path.endswith("?comments=1") else None
            ),
        )

        report = sync_once(FakeClient([task], comments={"a": [comment()]}))
        assert report.comments_written == 1
        assert harness["comment_stages"]

    def test_a_thread_that_disappears_is_removed(self, monkeypatch, harness):
        """Deleted, or trimmed below the floor. Either way it must stop being
        answerable."""
        task = closed_task()
        path = f"{task.url}?comments=1"
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, p, **k: state_for(p, "old") if p == path else None,
        )

        report = sync_once(FakeClient([task], comments={"a": []}))

        assert report.comments_removed == 1
        assert harness["deleted"] == [path]
        assert harness["forgotten"] == [path]

    def test_a_task_that_never_had_comments_removes_nothing(self, monkeypatch, harness):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        report = sync_once(FakeClient([closed_task()], comments={"a": []}))
        assert report.comments_removed == 0
        assert harness["deleted"] == []


class TestFailurePolicy:
    def test_an_unreadable_thread_freezes_the_cursor(self, monkeypatch, harness):
        """Unreachable is not the same as absent. Advancing past it would mean
        the discussion is never read again."""
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        report = sync_once(
            FakeClient([closed_task()], comment_error=OSError("connection reset"))
        )

        assert report.cursor_after == 100
        assert harness["cursor"] == []
        assert any("could not read comments" in e for e in report.errors)

    def test_the_description_is_still_indexed_when_comments_fail(
        self, monkeypatch, harness
    ):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        report = sync_once(
            FakeClient([closed_task()], comment_error=OSError("boom"))
        )
        assert report.inserted == 1

    def test_comments_can_be_turned_off(self, monkeypatch, harness):
        monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(FakeClient([closed_task()], comments={"a": [comment()]}))

        assert report.comments_written == 0
        assert harness["comment_stages"] == []
        assert report.inserted == 1


class TestScoping:
    """The list allowlist has to reach comments too.

    ingest_comments runs before task_is_eligible, which is where the allowlist
    is checked. A live poll proved the consequence: with the allowlist set to a
    single list, comment ingestion still read threads from 104 tasks across the
    whole workspace.
    """

    def test_a_disallowed_list_has_its_comments_skipped(self, monkeypatch, harness):
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"some-other-list"}))
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(FakeClient([closed_task()], comments={"a": [comment()]}))

        assert report.comments_written == 0
        assert harness["comment_stages"] == []

    def test_a_blocked_list_has_its_comments_skipped(self, monkeypatch, harness):
        monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset({"901113478234"}))
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(FakeClient([closed_task()], comments={"a": [comment()]}))
        assert report.comments_written == 0

    def test_an_allowed_list_still_gets_its_thin_tasks_read(self, monkeypatch, harness):
        """Only the list half of the gate is repeated. A thin description is
        precisely when the thread matters."""
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"901113478234"}))
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(
            FakeClient([closed_task(description="thin")], comments={"a": [comment()]})
        )

        assert report.tasks_eligible == 0
        assert report.comments_written == 1

    @pytest.mark.parametrize(
        "setting, value",
        [("ALLOWED_LIST_IDS", frozenset({"some-other-list"})),
         ("BLOCKED_LIST_IDS", frozenset({"901113478234"}))],
    )
    def test_a_thread_indexed_before_its_list_left_scope_is_removed(
        self, monkeypatch, harness, setting, value
    ):
        """Moved off the allowlist, or its list blocked, after it was indexed.
        Its documents were pruned and its discussion stayed answerable."""
        monkeypatch.setattr(config, setting, value)
        task = closed_task()
        path = f"{task.url}?comments=1"
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, p, **k: state_for(p, "old") if p == path else None,
        )

        report = sync_once(FakeClient([task], comments={"a": [comment()]}))

        assert report.comments_removed == 1
        assert harness["deleted"] == [path] and harness["forgotten"] == [path]
        assert harness["comment_stages"] == []


class TestRecheckSweep:
    """The changes the poll window structurally cannot see.

    Posting a comment moves the task's `date_updated`, so a new remark always
    lands in the window. Editing or deleting one does not; both were checked
    against the live API and left the timestamp untouched. Without this sweep a
    comment corrected after the fact, or withdrawn, would stay answerable until
    something else happened to that task.
    """

    @staticmethod
    def indexed(task, content_hash="stale"):
        return DocumentState(
            collection=config.COMMENT_COLLECTION,
            source_path=f"{task.url}?comments=1",
            document_key="k",
            content_hash=content_hash,
            chunk_count=1,
            metadata={"clickup_task_id": task.id},
        )

    def test_an_edited_comment_is_caught_even_though_the_window_missed_it(
        self, monkeypatch, harness
    ):
        """The whole point. The task is not in the window at all; the sweep is
        the only thing that looks at it."""
        task = closed_task()
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(
            inventory, "least_recently_checked", lambda *a, **k: [self.indexed(task)]
        )

        # Empty window: an edit does not move date_updated, so the poll never
        # sees this task.
        report = sync_once(
            FakeClient([task], comments={"a": [comment()]}, in_window=False)
        )

        assert report.tasks_seen == 0, "the window found nothing, as intended"
        assert report.comments_rechecked == 1
        assert report.comments_written == 1
        assert harness["comment_stages"] == [f"{task.url}?comments=1"]

    def test_a_thread_that_has_not_changed_costs_only_a_lookup(
        self, monkeypatch, harness
    ):
        from clickup.comments import comment_document

        task = closed_task()
        current = comment_document(task, [comment()])
        monkeypatch.setattr(
            inventory, "least_recently_checked",
            lambda *a, **k: [self.indexed(task, current.content_hash)],
        )
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, path, **k: self.indexed(task, current.content_hash),
        )

        report = sync_once(
            FakeClient([task], comments={"a": [comment()]}, in_window=False)
        )

        assert report.comments_rechecked == 1
        assert report.comments_unchanged == 1
        assert harness["comment_stages"] == []

    def test_every_thread_looked_at_is_marked_checked(self, monkeypatch, harness):
        """Otherwise the same head sits at the front of the queue forever and
        the threads behind it are never reached."""
        marked = []
        task = closed_task()
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(
            inventory, "least_recently_checked", lambda *a, **k: [self.indexed(task)]
        )
        monkeypatch.setattr(
            inventory, "mark_checked", lambda coll, path, **k: marked.append(path)
        )

        sync_once(FakeClient([task], comments={"a": [comment()]}, in_window=False))
        assert marked == [f"{task.url}?comments=1"]

    def test_a_row_without_a_task_id_is_marked_rather_than_retried_forever(
        self, monkeypatch, harness
    ):
        marked = []
        orphan = DocumentState(
            collection=config.COMMENT_COLLECTION, source_path="p",
            document_key="k", content_hash="h", chunk_count=1, metadata={},
        )
        monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [orphan])
        monkeypatch.setattr(
            inventory, "mark_checked", lambda coll, path, **k: marked.append(path)
        )

        report = sync_once(FakeClient([]))
        assert marked == ["p"]
        assert report.comments_rechecked == 0

    def test_a_task_that_cannot_be_read_is_left_unmarked(self, monkeypatch, harness):
        """A read that failed is not evidence the task is gone (FR-25). Leaving
        it unmarked is what brings the sweep back to it."""
        marked = []
        task = closed_task()

        class Broken(FakeClient):
            def get_task(self, task_id):
                raise OSError("connection reset")

        monkeypatch.setattr(
            inventory, "least_recently_checked", lambda *a, **k: [self.indexed(task)]
        )
        monkeypatch.setattr(
            inventory, "mark_checked", lambda coll, path, **k: marked.append(path)
        )

        report = sync_once(Broken([task], in_window=False))
        assert marked == []
        assert report.comments_rechecked == 0

    def test_the_sweep_never_moves_the_cursor(self, monkeypatch, harness):
        """It is catch-up work beside the window pass, not part of it."""
        task = closed_task()
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        monkeypatch.setattr(
            inventory, "least_recently_checked", lambda *a, **k: [self.indexed(task)]
        )

        report = sync_once(
            FakeClient([task], comments={"a": [comment()]}, in_window=False)
        )
        assert report.cursor_after == 500
        assert harness["cursor"] == []

    def test_the_sweep_can_be_turned_off(self, monkeypatch, harness):
        """Its switch governs the comment threads only. The linked-file
        re-check scans the document collection on its own switch."""
        scanned = []
        monkeypatch.setattr(config, "COMMENT_RECHECK_ENABLED", False)
        monkeypatch.setattr(
            inventory, "least_recently_checked",
            lambda collection, *a, **k: scanned.append(collection) or [],
        )

        sync_once(FakeClient([]))
        assert config.COMMENT_COLLECTION not in scanned, "switched off, it should not even scan"

    def test_a_zero_limit_means_every_thread_not_none(self, monkeypatch, harness):
        """0 is unbounded, consistent with every other cap. The switch above is
        how you turn the sweep off."""
        seen = {}
        monkeypatch.setattr(config, "COMMENT_RECHECK_PER_POLL", 0)
        monkeypatch.setattr(
            inventory, "least_recently_checked",
            lambda coll, *, limit, **k: seen.setdefault("limit", limit) and [] or [],
        )
        sync_once(FakeClient([]))
        assert seen["limit"] is None, "0 must reach the inventory as no limit"

    def test_a_failed_scan_does_not_break_the_poll(self, monkeypatch, harness):
        def boom(*a, **k):
            raise OSError("database gone")

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "least_recently_checked", boom)

        report = sync_once(FakeClient([closed_task()], comments={"a": [comment()]}))
        # The window pass still did its work.
        assert report.inserted == 1

    def test_a_re_read_task_now_out_of_scope_has_its_thread_removed(self, monkeypatch, harness):
        task = closed_task()
        path = f"{task.url}?comments=1"
        monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset({"some-other-list"}))
        monkeypatch.setattr(
            inventory, "least_recently_checked", lambda *a, **k: [self.indexed(task)]
        )
        monkeypatch.setattr(
            inventory, "lookup",
            lambda collection, p, **k: state_for(p, "old") if p == path else None,
        )

        report = sync_once(FakeClient([task], comments={"a": [comment()]}, in_window=False))

        assert report.comments_removed == 1
        assert harness["deleted"] == [path]

    def test_a_shutdown_ends_the_sweep_between_threads(self, monkeypatch, harness):
        first, second = closed_task("a"), closed_task("b")
        stop = threading.Event()
        reads: list[str] = []
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(
            inventory, "least_recently_checked",
            lambda *a, **k: [self.indexed(first), self.indexed(second)],
        )

        class Stopping(FakeClient):
            def get_task(self, task_id):
                reads.append(task_id)
                stop.set()
                return super().get_task(task_id)

        sync.recheck_comment_threads(Stopping([first, second]), SyncReport(), stop=stop)

        assert reads == ["a"]

    def test_a_stop_while_waiting_on_clickup_ends_the_sweep(self, monkeypatch, harness):
        first, second = closed_task("a"), closed_task("b")
        reads: list[str] = []
        monkeypatch.setattr(
            inventory, "least_recently_checked",
            lambda *a, **k: [self.indexed(first), self.indexed(second)],
        )

        class Waiting(FakeClient):
            def get_task(self, task_id):
                reads.append(task_id)
                raise ClickUpStopped("stopped while waiting to call ClickUp")

        sync.recheck_comment_threads(Waiting([first, second]), SyncReport(), stop=threading.Event())

        assert reads == ["a"], "a shutdown is not a task that could not be read"


class TestADatabaseBlipOnOneThread:
    """The comment inventory calls were the only ones on a task's path with no
    guard, so one failed lookup ended the poll: every later task, the cursor
    it had earned, and all three sweeps."""

    def test_the_rest_of_the_poll_still_runs(self, monkeypatch, harness):
        first, second = closed_task("a", 200), closed_task("b", 300)
        broken = f"{first.url}?comments=1"

        def lookup(collection, path, **k):
            if collection == config.COMMENT_COLLECTION and path == broken:
                raise OSError("server closed the connection unexpectedly")
            return None

        monkeypatch.setattr(inventory, "lookup", lookup)
        swept: list[bool] = []
        monkeypatch.setattr(
            sync, "recheck_references", lambda client, report, **k: swept.append(True)
        )

        report = sync_once(FakeClient(
            [first, second], comments={"a": [comment()], "b": [comment(cid="c2")]}
        ))

        assert report.inserted == 2, "both descriptions, the second task's included"
        assert report.comments_written == 1
        assert any("comment inventory" in e for e in report.errors)
        assert harness["cursor"] == [], "the failed thread holds the cursor"
        assert swept == [True], "the sweeps still ran"

    def test_a_failed_record_leaves_the_thread_unsettled(self, monkeypatch, harness):
        def down(**kw):
            raise OSError("connection refused")

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "record", down)
        report = SyncReport()

        assert sync.ingest_comments(closed_task(), None, report, comments=[comment()]) is False
        assert any("comment inventory" in e for e in report.errors)
