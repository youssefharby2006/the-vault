"""The decision that keeps the index correct, and the cursor that keeps it complete."""

from __future__ import annotations

import contextlib

import pytest

from clickup import config, sync
from attachments.model import ReferenceDiff
from clickup.model import Task, VaultDocument
from clickup.sync import Outcome, SyncReport, ingest_document, sync_once
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState

from test_clickup_model import task_payload


def document(markdown="body text", path="clickup://t/1") -> VaultDocument:
    return VaultDocument(
        key="clickup_report_1_description",
        source_url=path,
        title="Report",
        markdown=markdown,
        task_id="1",
        kind="description",
    )


def state_for(doc: VaultDocument, *, content_hash=None) -> DocumentState:
    return DocumentState(
        collection=config.COLLECTION,
        source_path=doc.source_path,
        document_key=doc.key,
        content_hash=content_hash or doc.content_hash,
        chunk_count=3,
        title=doc.title,
    )


@pytest.fixture
def pipeline(monkeypatch):
    """Stub the expensive stages and capture what the decision asked for."""
    calls = {"stages": [], "recorded": [], "cursor": [], "indexed": []}

    # Off for the document tests. Comment ingestion runs for every task and has
    # its own file; leaving it on here would make every one of these assert
    # something it is not about.
    monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
    monkeypatch.setattr(sync, "document_lock", lambda key: contextlib.nullcontext())
    monkeypatch.setattr(
        sync, "_run_stages",
        lambda doc, **_: (calls["stages"].append(doc.key) or 5),
    )
    monkeypatch.setattr(
        inventory, "record", lambda **kw: calls["recorded"].append(kw)
    )
    monkeypatch.setattr(
        inventory, "documents_by_metadata",
        lambda *a, **k: calls["indexed"],
    )
    monkeypatch.setattr(
        inventory, "write_cursor",
        lambda name, position, **kw: calls["cursor"].append(position),
    )
    monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "mark_checked", lambda *a, **k: None)
    # The reference diff and its sweep read the reference table; stubbed so
    # these stay unit tests. Reference behaviour has its own file.
    monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
    monkeypatch.setattr(sync, "withdraw_task_references", lambda task: ReferenceDiff())
    monkeypatch.setattr(sync.reference_store, "task_ids_known", lambda **k: [])
    return calls


class TestThreeWayDecision:
    def test_an_unseen_document_is_inserted(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        outcome, chunks = ingest_document(document())
        assert outcome is Outcome.INSERTED and chunks == 5
        assert pipeline["stages"] == ["clickup_report_1_description"]

    def test_an_identical_document_does_no_work_at_all(self, monkeypatch, pipeline):
        """ClickUp's date_updated moves on every comment, so a closed task
        reappears in the window all week. This is what makes that cheap."""
        doc = document()
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: state_for(doc))
        outcome, chunks = ingest_document(doc)
        assert outcome is Outcome.UNCHANGED and chunks == 0
        assert pipeline["stages"] == []
        assert pipeline["recorded"] == []

    def test_a_changed_document_replaces_rather_than_merges(self, monkeypatch, pipeline):
        doc = document(markdown="revised body")
        monkeypatch.setattr(
            inventory, "lookup", lambda *a, **k: state_for(doc, content_hash="stale")
        )
        outcome, _ = ingest_document(doc)
        assert outcome is Outcome.REPLACED
        # The stages run again. write_rows always deletes the source's old rows
        # in the same transaction, because a shorter revision produces fewer
        # chunks with different ids and an upsert alone would leave the surplus
        # in the index forever; the DB-backed integration test covers that half.
        assert pipeline["stages"] == ["clickup_report_1_description"]

    def test_the_inventory_is_written_only_after_the_chunks_land(
        self, monkeypatch, pipeline
    ):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(sync, "_run_stages", lambda doc, **_: 0)
        outcome, _ = ingest_document(document())
        assert outcome is Outcome.SKIPPED
        # No row, so the next poll treats it as new instead of trusting a claim
        # that nothing can retrieve.
        assert pipeline["recorded"] == []

    def test_a_busy_document_holds_the_cursor(self, monkeypatch, pipeline):
        """The holder may have read an older version, or died holding the lock.
        Passing the cursor on its word left the newer text unindexed for good."""
        from ingestion_pipeline.locks import DocumentBusy

        def busy(key):
            raise DocumentBusy(key)

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(sync, "document_lock", busy)
        outcome, _ = ingest_document(document())
        assert outcome is Outcome.FAILED and not outcome.is_settled
        assert pipeline["recorded"] == []


class FakeClient:
    def __init__(self, tasks, fail_on: set[str] | None = None, comments=None):
        self._tasks = tasks
        self._fail_on = fail_on or set()
        self.comments = comments or {}
        self.closed = False

    def finished_tasks_since(self, cursor_ms, *, limit=None, keep=None):
        # The real listing's rule: finished, or kept by the caller.
        due = [t for t in self._tasks if t.date_updated > cursor_ms]
        due = [t for t in due if t.is_finished or (keep is not None and keep(t))]
        return due[: limit or None]

    def get_task(self, task_id):
        if task_id in self._fail_on:
            raise RuntimeError("ClickUp is down")
        return next(t for t in self._tasks if t.id == task_id)

    def comments_for(self, task_id):
        return self.comments.get(task_id, [])

    def close(self):
        self.closed = True


def closed_task(identifier, updated, description="x" * 600):
    return Task.parse(
        task_payload(id=identifier, date_updated=updated,
                     markdown_description=description)
    )


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 500)
    monkeypatch.setattr(config, "require_credentials", lambda: None)


class TestWatermark:
    def test_a_clean_pass_advances_to_the_newest_task(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        client = FakeClient([closed_task("a", 200), closed_task("b", 300)])
        report = sync_once(client)

        assert report.inserted == 2
        assert report.cursor_after == 300
        assert pipeline["cursor"] == [300]

    def test_a_transient_failure_freezes_the_cursor_at_the_last_good_task(
        self, monkeypatch, pipeline
    ):
        """The tail gets re-read next poll. Everything already indexed costs one
        hash comparison, so re-reading is cheap and skipping would be permanent."""
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        client = FakeClient(
            [closed_task("a", 200), closed_task("b", 300), closed_task("c", 400)],
            fail_on={"b"},
        )
        report = sync_once(client)

        assert report.cursor_after == 200
        assert pipeline["cursor"] == [200]

    def test_later_tasks_still_run_after_a_failure(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        client = FakeClient(
            [closed_task("a", 200), closed_task("b", 300), closed_task("c", 400)],
            fail_on={"b"},
        )
        report = sync_once(client)

        # a and c both indexed; only the watermark is held back.
        assert report.inserted == 2
        assert report.errors

    def test_an_empty_poll_leaves_the_cursor_alone(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        report = sync_once(FakeClient([]))
        assert report.cursor_after == 500
        assert pipeline["cursor"] == []

    def test_ineligible_tasks_do_not_hold_the_cursor(self, monkeypatch, pipeline):
        """An admin bucket with no content is settled, not failed."""
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        client = FakeClient([closed_task("a", 200, description="")])
        report = sync_once(client)

        assert report.tasks_eligible == 0
        assert report.cursor_after == 200

    def test_a_failure_to_start_reports_rather_than_raising(self, monkeypatch):
        def boom():
            raise RuntimeError("CLICKUP_TOKEN is not set")

        monkeypatch.setattr(config, "require_credentials", boom)
        report = sync_once()
        assert report.errors and "CLICKUP_TOKEN" in report.errors[0]

    def test_a_caller_supplied_client_is_not_closed(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        client = FakeClient([])
        sync_once(client)
        assert not client.closed

    def test_a_busy_document_holds_the_cursor_below_its_task(self, monkeypatch, pipeline):
        from ingestion_pipeline.locks import DocumentBusy

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)
        locked: list[str] = []

        def lock(key):
            locked.append(key)
            if len(locked) == 2:
                raise DocumentBusy(key)
            return contextlib.nullcontext()

        monkeypatch.setattr(sync, "document_lock", lock)

        report = sync_once(FakeClient([closed_task("a", 200), closed_task("b", 300)]))

        assert report.cursor_after == 200
        assert pipeline["cursor"] == [200]
        assert report.errors == [], "a lock held elsewhere is not an error"

    def test_a_failed_task_sharing_a_millisecond_is_not_passed(self, monkeypatch, pipeline):
        """A bulk close stamps many tasks alike. A cursor written at that
        millisecond hid the failed one from every later poll."""
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)
        client = FakeClient([closed_task("a", 200), closed_task("b", 200)], fail_on={"b"})

        report = sync_once(client)

        assert report.cursor_after == 199
        assert pipeline["cursor"] == [199]
        assert "b" in [t.id for t in client.finished_tasks_since(report.cursor_after)]


def _already_indexed(tasks, client, monkeypatch):
    """Make `inventory.lookup` agree with the documents these tasks produce.

    Built with the real `documents_for` rather than a hand-written hash, so the
    test exercises the same equality the sync does.
    """
    known = {}
    for task in tasks:
        documents = sync.documents_for(task, client, SyncReport()).documents
        for document in documents:
            known[document.source_path] = document

    monkeypatch.setattr(
        inventory,
        "lookup",
        lambda collection, path: (
            state_for(known[path]) if path in known else None
        ),
    )


class TestPollBudgets:
    """Looking at a task and rebuilding one cost different amounts, so they are
    bounded separately.

    The single cap that used to do both meant a poll could end without having
    looked at tasks it already knew were due, and say nothing about it. Thirty
    tasks were due against a cap of twenty-five and five were silently deferred.
    """

    def test_every_due_task_is_looked_at(self, monkeypatch, pipeline):
        """Unchanged tasks cost a hash comparison. Deferring them saves nothing
        and leaves the poll knowingly incomplete."""
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        tasks = [closed_task(f"t{n}", 100 + n) for n in range(40)]
        client = FakeClient(tasks)
        _already_indexed(tasks, client, monkeypatch)

        report = sync_once(client)

        assert report.tasks_seen == 40
        assert report.unchanged == 40
        assert report.deferred == 0

    def test_the_rebuild_budget_stops_the_pass(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        tasks = [closed_task(f"t{n}", 100 + n) for n in range(10)]

        report = sync_once(FakeClient(tasks), max_ingests=3)

        assert report.inserted == 3
        assert report.deferred == 7

    def test_a_deferred_tail_is_re_read_not_skipped(self, monkeypatch, pipeline):
        """The cursor must not advance past work nobody did, or the deferred
        tasks are lost rather than delayed."""
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        tasks = [closed_task(f"t{n}", 100 + n) for n in range(10)]

        report = sync_once(FakeClient(tasks), max_ingests=3)

        # The third task's date_updated, not the tenth.
        assert report.cursor_after == 102
        assert pipeline["cursor"] == [102]

    def test_a_truncated_read_is_not_silent(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        tasks = [closed_task(f"t{n}", 100 + n) for n in range(10)]
        client = FakeClient(tasks)
        _already_indexed(tasks, client, monkeypatch)

        report = sync_once(client, max_tasks=5)

        assert report.truncated is True

    def test_a_truncated_read_does_not_pass_tasks_cut_off_in_its_last_millisecond(
        self, monkeypatch, pipeline
    ):
        """The listing asks for strictly later tasks, so a cursor at the last
        listed millisecond would never list the ones the cap cut off there."""
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        tasks = [closed_task("a", 100), closed_task("b", 105), closed_task("c", 105)]
        client = FakeClient(tasks)
        _already_indexed(tasks, client, monkeypatch)

        report = sync_once(client, max_tasks=2)

        assert report.truncated is True
        assert report.cursor_after == 104, "c, cut off at 105, is listed next poll"

    def test_a_normal_poll_reports_no_truncation(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        tasks = [closed_task("a", 200)]
        client = FakeClient(tasks)
        _already_indexed(tasks, client, monkeypatch)

        report = sync_once(client, max_tasks=50)
        assert report.truncated is False
        assert report.deferred == 0


class TestParentResolution:
    """The parent's name costs a request, so it is cached per poll and never
    allowed to fail the task it decorates."""

    def test_siblings_share_one_lookup(self, monkeypatch):
        calls = []

        class Client:
            def get_task(self, task_id):
                calls.append(task_id)
                return closed_task("p", 1)

        cache: dict[str, str] = {}
        client = Client()
        children = [
            Task.parse(task_payload(id=f"c{n}", parent="p", date_updated=100 + n))
            for n in range(5)
        ]
        for child in children:
            sync.parent_name_for(child, client, cache)

        assert calls == ["p"], "one lookup for five siblings"

    def test_a_top_level_task_costs_no_lookup(self):
        class Client:
            def get_task(self, task_id):
                raise AssertionError("must not be called for a top-level task")

        assert sync.parent_name_for(closed_task("a", 100), Client(), {}) == ""

    def test_an_unreadable_parent_is_survivable(self):
        """A parent that cannot be read costs a nicer label and nothing else. It
        must not fail a task whose own content is fine."""

        class Client:
            def get_task(self, task_id):
                raise RuntimeError("ClickUp is down")

        child = Task.parse(task_payload(id="c1", parent="p"))
        assert sync.parent_name_for(child, Client(), {}) == ""


class TestFullBackfill:
    """Tasks that finished before the cursor was first written are unreachable
    by the incremental path: it asks for `date_updated > cursor`, and they are
    all below it. 34 eligible ClickUp documents sat unindexed for exactly this
    reason."""

    def test_the_cursor_hides_older_tasks_from_a_normal_poll(
        self, monkeypatch, pipeline
    ):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        tasks = [closed_task("old", 200), closed_task("new", 900)]

        report = sync_once(FakeClient(tasks))

        assert report.tasks_seen == 1

    def test_since_reaches_them(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        tasks = [closed_task("old", 200), closed_task("new", 900)]

        report = sync_once(FakeClient(tasks), since=0)

        assert report.tasks_seen == 2
        assert report.inserted == 2

    def test_a_backfill_never_moves_the_cursor_backwards(
        self, monkeypatch, pipeline
    ):
        """Reading from 0 must not rewind the watermark, or the next normal poll
        re-reads the whole workspace."""
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        tasks = [closed_task("old", 200), closed_task("new", 900)]

        report = sync_once(FakeClient(tasks), since=0)

        assert report.cursor_after == 900
        assert all(position >= 500 for position in pipeline["cursor"])

    def test_a_since_after_the_cursor_does_not_jump_it(self, monkeypatch, pipeline):
        """What lies between the cursor and `since` was never listed, so a
        cursor moved past it lost any task still waiting there."""
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 500)
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)

        report = sync_once(FakeClient([closed_task("new", 900)]), since=800)

        assert report.inserted == 1
        assert report.cursor_after == 500
        assert pipeline["cursor"] == []


class TestOutcomeSettling:
    @pytest.mark.parametrize(
        "outcome",
        [Outcome.INSERTED, Outcome.REPLACED, Outcome.UNCHANGED, Outcome.SKIPPED],
    )
    def test_everything_except_failure_lets_the_cursor_pass(self, outcome):
        assert outcome.is_settled

    def test_failure_does_not(self):
        assert not Outcome.FAILED.is_settled

    def test_the_report_counts_every_outcome(self):
        report = SyncReport()
        for outcome in Outcome:
            report.record(outcome)
        assert (report.inserted, report.replaced, report.unchanged,
                report.skipped, report.failed) == (1, 1, 1, 1, 1)


class TestAttachmentFailuresAndTheCursor:
    """A download that could not be reached must not be mistaken for one that
    cannot be read. The first has to be retried; the second never will succeed,
    and holding the cursor for it would stall the sync forever."""

    @staticmethod
    def task_with_attachment(identifier="a", updated=200):
        return Task.parse(task_payload(
            id=identifier,
            date_updated=updated,
            markdown_description="x" * 600,
            attachments=[{"id": "att1", "title": "report.pdf", "extension": "pdf",
                          "size": 1000, "url": "https://files/att1"}],
        ))

    def client_raising(self, error):
        task = self.task_with_attachment()

        class Client(FakeClient):
            def download_attachment(self, task_id, attachment_id, **kwargs):
                raise error

        return Client([task])

    def test_an_outage_freezes_the_cursor(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(self.client_raising(OSError("connection reset")))

        # The description still got indexed; only the watermark is held back, so
        # the next poll comes back for the attachment.
        assert report.inserted == 1
        assert report.cursor_after == 0
        assert pipeline["cursor"] == []

    def test_an_unreadable_file_does_not_freeze_the_cursor(self, monkeypatch, pipeline):
        """A scanned PDF with no text layer will not parse on the next poll
        either. Holding the cursor for it would stop every later task forever."""
        from clickup.readers import UnreadableDocument

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(self.client_raising(UnreadableDocument("no text layer")))

        assert report.cursor_after == 200
        assert pipeline["cursor"] == [200]
        assert report.files_skipped == 1 and "no text layer" in report.file_skips[0]
        assert report.errors == [], "counted as a skip, not reported as a failure"
        assert "report.pdf" not in report.file_skips[0], "identifiers only (FR-30)"
        assert "?attachment=att1" in report.file_skips[0]

    def test_a_vanished_attachment_does_not_freeze_the_cursor(
        self, monkeypatch, pipeline
    ):
        from clickup.client import AttachmentGone

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(self.client_raising(AttachmentGone("deleted")))

        assert report.cursor_after == 200

    def test_an_oversized_download_is_a_skip_not_an_outage(self, monkeypatch, pipeline):
        """The same file passes the ceiling on every poll. Treated as a failure
        it held the cursor on this task for good."""
        from clickup.client import AttachmentTooLarge

        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(self.client_raising(AttachmentTooLarge("exceeded 100 bytes")))

        assert report.cursor_after == 200
        assert report.files_skipped == 1
        assert "CLICKUP_MAX_ATTACHMENT_BYTES" in report.file_skips[0]
        assert report.errors == []

    def test_a_readable_attachment_is_indexed_beside_the_description(
        self, monkeypatch, pipeline
    ):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        monkeypatch.setattr(sync, "to_markdown", lambda *a, **k: "parsed body " * 40)

        task = self.task_with_attachment()

        class Client(FakeClient):
            def download_attachment(self, task_id, attachment_id, **kwargs):
                return b"%PDF-1.7 bytes"

        report = sync_once(Client([task]))

        assert report.inserted == 2
        assert report.cursor_after == 200


class TestDatabaseOutageDuringPruning:
    """A database that cannot be reached must not take the poll down with it.

    prune_removed_documents runs for every task, eligible or not. When it raised,
    the exception escaped process_task and aborted every remaining task in the
    batch. CI found this: with no PostgreSQL on the runner, seven tests that
    never meant to touch a database failed inside it.
    """

    def test_a_failed_prune_freezes_the_cursor_without_killing_the_poll(
        self, monkeypatch, pipeline
    ):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        def unreachable(*a, **k):
            raise OSError("connection refused")

        monkeypatch.setattr(inventory, "documents_by_metadata", unreachable)

        report = sync_once(FakeClient([closed_task("a", 200), closed_task("b", 300)]))

        # Both tasks were still visited, the cursor did not move, and the reason
        # is in the report rather than in a traceback.
        assert report.tasks_seen == 2
        assert report.cursor_after == 100
        assert pipeline["cursor"] == []
        assert any("removed documents" in e for e in report.errors)

    def test_a_prune_that_works_still_lets_the_cursor_move(self, monkeypatch, pipeline):
        monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)

        report = sync_once(FakeClient([closed_task("a", 200)]))

        assert report.cursor_after == 200
        assert not report.errors


class TestReopenedTask:
    """The listing keeps only finished tasks. One that has left its finished
    status is kept when the index still holds what it produced, so the prune
    that already exists for withdrawn documents runs for it too."""

    def test_a_task_that_left_its_finished_status_loses_its_documents(self, monkeypatch, pipeline):
        reopened = Task.parse(task_payload(
            id="r", date_updated=300, markdown_description="x" * 600,
            status={"status": "on hold", "type": "custom"},
        ))
        pipeline["indexed"].append(state_for(document(path="https://app.clickup.com/t/r")))
        deleted = []
        monkeypatch.setattr(sync, "delete_source", lambda dsn, collection, path: deleted.append(path) or 3)
        monkeypatch.setattr(inventory, "forget", lambda *a, **k: None)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(FakeClient([reopened]))

        assert deleted == ["https://app.clickup.com/t/r"]
        assert report.removed == 1 and report.tasks_eligible == 0
        assert report.cursor_after == 300, "settled, so the watermark passes it"

    def test_a_reopened_task_nothing_was_indexed_for_is_not_even_fetched(self, monkeypatch, pipeline):
        reopened = Task.parse(task_payload(
            id="r", date_updated=300, status={"status": "on hold", "type": "custom"},
        ))
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
        client = FakeClient([reopened])
        fetched = []
        original = client.get_task
        client.get_task = lambda task_id: fetched.append(task_id) or original(task_id)

        report = sync_once(client)

        assert fetched == [] and report.tasks_seen == 0

    def test_an_unanswerable_index_keeps_the_task_rather_than_dropping_it(self, monkeypatch, pipeline):
        """Fail visibly: the prune then fails and freezes the cursor."""
        def unreachable(*a, **k):
            raise RuntimeError("database down")
        monkeypatch.setattr(inventory, "documents_by_metadata", unreachable)
        reopened = Task.parse(task_payload(
            id="r", date_updated=300, status={"status": "on hold", "type": "custom"},
        ))
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)

        report = sync_once(FakeClient([reopened]))

        assert report.tasks_seen == 1
        assert report.cursor_after == 0 and report.errors


class TestAnUnfinishedTaskIsRevisitedForEitherKind:
    """A task that leaves a finished status has to be looked at again so what
    it produced can go. Asking only about documents missed the task whose
    attachments were all deleted: no documents, one comment thread, and the
    listing never admitted it again, so the thread outlived the status that
    justified indexing it."""

    def task(self):
        return Task.parse(task_payload(id="t-unfinished", status={"status": "blocked", "type": "open"}))

    def test_documents_alone_still_admit_it(self, monkeypatch):
        monkeypatch.setattr(
            inventory, "documents_by_metadata",
            lambda collection, *a, **k: ["a document"] if collection == config.COLLECTION else [],
        )

        assert sync._still_indexed(self.task())

    def test_a_comment_thread_alone_admits_it(self, monkeypatch):
        monkeypatch.setattr(
            inventory, "documents_by_metadata",
            lambda collection, *a, **k: ["a thread"] if collection == config.COMMENT_COLLECTION else [],
        )

        assert sync._still_indexed(self.task()), "the thread must not outlive the status"

    def test_nothing_indexed_leaves_it_alone(self, monkeypatch):
        monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: [])

        assert not sync._still_indexed(self.task())

    def test_a_database_that_cannot_answer_keeps_the_task(self, monkeypatch):
        """Failing visibly beats dropping it in silence."""
        def explode(*a, **k):
            raise RuntimeError("connection reset")

        monkeypatch.setattr(inventory, "documents_by_metadata", explode)

        assert sync._still_indexed(self.task())


class TestADiscussionFollowsTheStatusToo:
    """A thread is a document, and only finished work is indexed. The comment
    path runs before the eligibility check, on purpose, because a description
    too thin to index is exactly when the discussion is the knowledge. It was
    skipping the whole gate rather than the half about description length, so
    an unfinished task's thread was written while its description was pruned.
    """

    def unfinished(self):
        return Task.parse(
            task_payload(id="t-blocked", status={"status": "blocked", "type": "open"})
        )

    def test_an_unfinished_task_has_its_thread_pruned_not_written(self, monkeypatch):
        pruned: list[str] = []
        written: list[str] = []
        monkeypatch.setattr(sync, "_prune_comments", lambda task, report: pruned.append(task.id) or True)
        monkeypatch.setattr(
            sync, "comment_document",
            lambda *a, **k: written.append("wrote") or None,
        )

        assert sync.ingest_comments(self.unfinished(), None, SyncReport(), {}, comments=[])

        assert pruned == ["t-blocked"], "the thread goes with the status"
        assert written == [], "and the thread is never even built"

    def test_a_finished_task_with_a_thin_description_still_gets_its_thread(self, monkeypatch):
        """The reason this path runs before eligibility in the first place."""
        built: list[str] = []
        task = Task.parse(task_payload(id="t-thin", description=""))
        monkeypatch.setattr(
            sync, "comment_document", lambda *a, **k: built.append(task.id) or None
        )
        monkeypatch.setattr(sync, "_prune_comments", lambda task, report: True)

        sync.ingest_comments(task, None, SyncReport(), {}, comments=[])

        assert built == ["t-thin"], "a thin description is exactly when the thread matters"
