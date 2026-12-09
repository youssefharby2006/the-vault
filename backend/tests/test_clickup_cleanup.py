"""Removing what ClickUp no longer has, slowly and only on real evidence.

The rules under test are the ones that decide whether client work leaves the
index. Two halves:

  * what counts as evidence, which needs no database
  * what actually happens on the third confirmed miss, which needs one
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

from clickup import cleanup, config
from clickup import source as clickup_source

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def response(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.clickup.com/api/v2/task/t1")
    return httpx.HTTPStatusError(
        "boom", request=request, response=httpx.Response(status, request=request)
    )


class TestWhatCountsAsEvidence:
    """Only a 404 says a task is gone. This is the whole safety of the sweep."""

    def test_a_404_is_a_confirmed_miss(self):
        assert cleanup.is_confirmed_missing(response(404))

    @pytest.mark.parametrize("status", [401, 403, 429, 500, 502, 503])
    def test_nothing_else_is(self, status):
        assert not cleanup.is_confirmed_missing(response(status))

    def test_a_timeout_is_not(self):
        assert not cleanup.is_confirmed_missing(httpx.ReadTimeout("slow"))

    def test_a_404_wrapped_in_the_client_error_still_counts(self):
        """The client re-raises through its own type and its retry helper."""
        try:
            try:
                raise response(404)
            except httpx.HTTPStatusError as err:
                raise RuntimeError("task t1 could not be read") from err
        except RuntimeError as wrapped:
            assert cleanup.is_confirmed_missing(wrapped)


class TestBothConditionsNeverEither:
    """Three misses inside one afternoon is evidence one afternoon went badly."""

    def hours_ago(self, hours: float) -> datetime:
        return datetime.now(timezone.utc) - timedelta(hours=hours)

    def test_three_misses_across_the_window_is_ready(self):
        assert cleanup._ready_to_remove(3, self.hours_ago(73))

    def test_three_misses_inside_the_window_is_not(self):
        assert not cleanup._ready_to_remove(3, self.hours_ago(2))

    def test_the_window_alone_is_not_enough(self):
        assert not cleanup._ready_to_remove(2, self.hours_ago(500))

    def test_a_missing_first_stamp_refuses_rather_than_assumes(self):
        assert not cleanup._ready_to_remove(9, None)

    def test_a_naive_timestamp_is_read_as_utc(self):
        """Postgres can hand back a naive datetime depending on the column."""
        naive = (datetime.now(timezone.utc) - timedelta(hours=100)).replace(tzinfo=None)
        assert cleanup._ready_to_remove(3, naive)

    def test_the_window_can_be_turned_off_but_the_count_cannot(self, monkeypatch):
        monkeypatch.setattr(config, "MISSING_HOURS_BEFORE_DELETE", 0)
        assert cleanup._ready_to_remove(3, None)
        assert not cleanup._ready_to_remove(2, None)


# ------------------------------------------------------------------ with a db


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.ingested_documents')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


needs_db = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with inventory.sql applied at TEST_DATABASE_URL",
)

TASK = "cleanup-test-task"


@pytest.fixture
def indexed_task():
    """One task with a document row in the inventory, cleaned up after."""
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM ingested_documents WHERE metadata->>'clickup_task_id' = %s", (TASK,)
        )
        cur.execute(
            """
            INSERT INTO ingested_documents
                (collection, source_path, source_url, document_key, content_hash,
                 chunk_count, title, origin, metadata, status)
            VALUES (%s, %s, %s, %s, %s, 1, %s, 'clickup', %s::jsonb, 'active')
            """,
            (
                config.COLLECTION,
                f"https://app.clickup.com/t/{TASK}",
                f"https://app.clickup.com/t/{TASK}",
                f"clickup_{TASK}_description",
                "hash",
                "A test task",
                f'{{"clickup_task_id": "{TASK}", "clickup_task_name": "A test task"}}',
            ),
        )
        conn.commit()
    yield TASK
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM ingested_documents WHERE metadata->>'clickup_task_id' = %s", (TASK,)
        )
        conn.commit()


def counters(task_id: str) -> tuple[int, datetime | None, str]:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT consecutive_missing, first_missing_at, status FROM ingested_documents "
            "WHERE metadata->>'clickup_task_id' = %s",
            (task_id,),
        )
        row = cur.fetchone()
        return row if row else (0, None, "")


@needs_db
class TestCounters:
    def test_the_task_is_known_to_the_sweep(self, indexed_task):
        found = [t for t in cleanup.known_tasks(url=DSN) if t.task_id == indexed_task]
        assert found and found[0].task_name == "A test task"

    def test_a_miss_is_counted_and_stamped_once(self, indexed_task):
        first_count, first_stamp = cleanup._record_miss(indexed_task, url=DSN)
        second_count, second_stamp = cleanup._record_miss(indexed_task, url=DSN)

        assert (first_count, second_count) == (1, 2)
        assert first_stamp is not None
        assert second_stamp == first_stamp, "the window measures from the first miss"
        assert counters(indexed_task)[2] == "missing"

    def test_an_answering_task_clears_its_counters(self, indexed_task):
        cleanup._record_miss(indexed_task, url=DSN)
        cleanup._record_miss(indexed_task, url=DSN)

        cleanup._clear_miss(indexed_task, url=DSN)

        misses, stamp, status = counters(indexed_task)
        assert (misses, stamp, status) == (0, None, "active")


class TestTheSchedule:
    """The sweep runs in the refresh's weekend window, remembered across
    restarts. An in-memory counter would never fire in development, where the
    backend reloads whenever a file is saved."""

    def run_loop_once(self, monkeypatch, *, window_open, last_run, enabled=True):
        import asyncio
        from datetime import datetime

        from clickup import sync
        from ingestion_pipeline import inventory
        from refresh import config as refresh_config

        swept: list[str] = []
        written: list[int] = []

        monkeypatch.setattr(config, "CLEANUP_ON_SCHEDULE", enabled)
        monkeypatch.setattr(config, "CLEANUP_ENABLED", True)
        monkeypatch.setattr(refresh_config, "window_is_open", lambda moment: window_open)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **kw: last_run)
        monkeypatch.setattr(inventory, "write_cursor", lambda name, value, **kw: written.append(value))

        class Report:
            errors: list[str] = []

            def summary(self):
                return "swept"

        import clickup.cleanup as cleanup_module

        monkeypatch.setattr(cleanup_module, "sweep", lambda *a, **k: swept.append("ran") or Report())

        asyncio.run(sync._cleanup_if_due())
        return swept, written, int(datetime.now().strftime("%Y%m%d"))

    def test_it_runs_inside_the_window(self, monkeypatch):
        swept, written, today = self.run_loop_once(monkeypatch, window_open=True, last_run=0)

        assert swept == ["ran"]
        assert written == [today], "the day is recorded only after it finished"

    def test_it_does_not_run_outside_the_window(self, monkeypatch):
        swept, written, _ = self.run_loop_once(monkeypatch, window_open=False, last_run=0)

        assert swept == [] and written == []

    def test_it_runs_once_per_day_however_many_polls(self, monkeypatch):
        from datetime import datetime

        today = int(datetime.now().strftime("%Y%m%d"))
        swept, written, _ = self.run_loop_once(monkeypatch, window_open=True, last_run=today)

        assert swept == [], "already swept today, and a restart must not repeat it"

    def test_turning_the_schedule_off_leaves_it_to_the_command(self, monkeypatch):
        swept, _, _ = self.run_loop_once(
            monkeypatch, window_open=True, last_run=0, enabled=False
        )

        assert swept == []

    def test_a_sweep_stopped_for_shutdown_does_not_mark_the_day(self, monkeypatch):
        """Otherwise a reload mid-sweep on a Saturday writes off the rest of it."""
        import asyncio

        from clickup import sync
        from ingestion_pipeline import inventory
        from refresh import config as refresh_config

        written: list[int] = []
        given: list[object] = []
        monkeypatch.setattr(config, "CLEANUP_ON_SCHEDULE", True)
        monkeypatch.setattr(config, "CLEANUP_ENABLED", True)
        monkeypatch.setattr(refresh_config, "window_is_open", lambda moment: True)
        monkeypatch.setattr(inventory, "read_cursor", lambda name, **kw: 0)
        monkeypatch.setattr(inventory, "write_cursor", lambda name, value, **kw: written.append(value))
        halt = threading.Event()

        def sweep(*a, stop=None, **k):
            given.append(stop)
            stop.set()  # the shutdown lands mid-sweep
            return cleanup.CleanupReport(stopped=True)

        monkeypatch.setattr(cleanup, "sweep", sweep)

        asyncio.run(sync._cleanup_if_due(halt))

        assert given == [halt], "the sweep never saw the shutdown"
        assert written == []


class TestTheSweepStopsAndCloses:
    """It runs on a worker thread a cancel cannot reach, and it made a client
    it never closed. Nothing here touches ClickUp or a database."""

    class Client:
        def __init__(self, on_read=None):
            self.reads: list[str] = []
            self.on_read = on_read
            self.closed = False

        def get_task(self, task_id):
            self.reads.append(task_id)
            if self.on_read:
                self.on_read()
            return {"id": task_id}

        def close(self):
            self.closed = True

    @pytest.fixture(autouse=True)
    def known(self, monkeypatch):
        tasks = [
            cleanup.KnownTask(task_id="t1", task_name="", list_name=""),
            cleanup.KnownTask(task_id="t2", task_name="", list_name=""),
        ]
        monkeypatch.setattr(config, "CLEANUP_ENABLED", True)
        monkeypatch.setattr(cleanup, "known_tasks", lambda **kw: list(tasks))
        monkeypatch.setattr(
            cleanup, "_record_miss", lambda *a, **k: pytest.fail("counted a miss")
        )
        monkeypatch.setattr(cleanup, "_clear_miss", lambda *a, **k: None)

    def test_a_stop_ends_it_between_tasks(self):
        stop = threading.Event()
        client = self.Client(on_read=stop.set)

        report = cleanup._sweep(client, url="unused", stop=stop)

        assert client.reads == ["t1"]
        assert report.stopped and report.tasks_removed == 0

    def test_a_stop_while_waiting_on_clickup_ends_it(self):
        from clickup.client import ClickUpStopped

        client = self.Client()

        def waiting(task_id):
            client.reads.append(task_id)
            raise ClickUpStopped("stopped while waiting to call ClickUp")

        client.get_task = waiting

        report = cleanup._sweep(client, url="unused", stop=threading.Event())

        assert client.reads == ["t1"] and report.stopped
        assert report.failed == 0, "shutting down is not a check that failed"

    def test_a_stopped_sweep_forgets_nothing(self, monkeypatch):
        monkeypatch.setattr(
            cleanup, "_forget_old_references", lambda *a, **k: pytest.fail("forgot while stopping")
        )
        stop = threading.Event()
        stop.set()

        assert cleanup.sweep(self.Client(), url="unused", stop=stop).stopped

    def test_the_client_it_makes_it_closes(self, monkeypatch):
        made: list[TestTheSweepStopsAndCloses.Client] = []

        def make(*, stop=None):
            made.append(self.Client())
            return made[-1]

        monkeypatch.setattr(cleanup, "build_client", make)

        cleanup._sweep(url="unused")

        assert [client.closed for client in made] == [True]

    def test_the_client_it_makes_comes_from_the_source_switch(self, monkeypatch):
        """Through `clickup.source`, so a gateway deployment is checked too.

        Built as a `ClickUpClient` directly, every check went to
        api.clickup.com with a gateway key, was refused with a 401, and was
        counted as an outage, so no task was ever confirmed gone.
        `clickup.source` is covered on its own in test_clickup_source.py.
        """
        assert cleanup.build_client is clickup_source.build_client

    def test_a_client_passed_in_is_left_open(self):
        client = self.Client()
        cleanup._sweep(client, url="unused")
        assert not client.closed


@needs_db
class TestWhatARemovalTakes:
    """Everything, for a task ClickUp no longer has.

    The two tasks this was first proven against carried no comments, so the
    comment half was code nobody had run. This builds one that has all three.
    """

    @pytest.fixture
    def task_with_everything(self):
        """Inventory rows for a description, a comment thread and a reference."""
        from attachments import store as reference_store
        from attachments.model import Reference, TaskFacts

        task = "cleanup-full-task"
        facts = TaskFacts(
            task_id=task,
            task_url=f"https://app.clickup.com/t/{task}",
            task_name="A task with everything",
            list_id="l1",
            list_name="A list",
        )
        reference = Reference(
            reference_id=f"{task}-ref",
            task_id=task,
            task_url=facts.task_url,
            task_name=facts.task_name,
            list_id="l1",
            list_name="A list",
            kind="file",
            provider="clickup",
            title="tracker.xlsx",
            url="https://files.example/tracker.xlsx",
            extension="xlsx",
            mimetype="",
            size_bytes=10,
            found_in="attachments",
        )

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM ingested_documents WHERE metadata->>'clickup_task_id' = %s", (task,)
            )
            for collection, suffix in (
                (config.COLLECTION, "description"),
                (config.COMMENT_COLLECTION, "comments"),
            ):
                cur.execute(
                    """
                    INSERT INTO ingested_documents
                        (collection, source_path, source_url, document_key, content_hash,
                         chunk_count, title, origin, metadata, status)
                    VALUES (%s, %s, %s, %s, 'hash', 1, %s, 'clickup', %s::jsonb, 'active')
                    """,
                    (
                        collection,
                        f"https://app.clickup.com/t/{task}?{suffix}",
                        facts.task_url,
                        f"clickup_{task}_{suffix}",
                        f"A task with everything ({suffix})",
                        f'{{"clickup_task_id": "{task}"}}',
                    ),
                )
            conn.commit()
        reference_store.sync_task(facts, [reference], comments_seen=True, url=DSN)

        yield task

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM ingested_documents WHERE metadata->>'clickup_task_id' = %s", (task,)
            )
            cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (task,))
            conn.commit()

    def counts(self, task: str) -> dict[str, int]:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM ingested_documents WHERE metadata->>'clickup_task_id' = %s",
                (task,),
            )
            inventory_rows = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM task_attachments WHERE task_id = %s", (task,))
            references = cur.fetchone()[0]
        return {"inventory": inventory_rows, "references": references}

    def test_documents_comments_references_and_inventory_all_go(
        self, task_with_everything, monkeypatch
    ):
        task = task_with_everything
        assert self.counts(task) == {"inventory": 2, "references": 1}

        known = [t for t in cleanup.known_tasks(url=DSN) if t.task_id == task]
        assert known, "the sweep can see it"

        report = cleanup.CleanupReport()
        cleanup._remove(known[0], misses=3, first_missing=None, report=report, url=DSN)

        assert self.counts(task) == {"inventory": 0, "references": 0}
        assert report.documents_removed == 1, "the description"
        assert report.comment_threads_removed == 1, "the thread"
        assert report.references_removed == 1, "the file"
        assert report.tasks_removed == 1

    def test_a_reference_on_another_task_is_untouched(self, task_with_everything):
        """The delete is scoped to the task, which is the thing that would be
        catastrophic to get wrong."""
        from attachments import store as reference_store

        before = len(reference_store.all_references(url=DSN))
        known = [t for t in cleanup.known_tasks(url=DSN) if t.task_id == task_with_everything]

        cleanup._remove(known[0], 3, None, cleanup.CleanupReport(), url=DSN)

        assert len(reference_store.all_references(url=DSN)) == before - 1

    def test_the_log_says_what_went_by_id_not_by_name(self, task_with_everything, caplog):
        """FR-30: a task's name, its list and a document's title are routinely
        the client's. The source paths carry ids, which is enough to find them."""
        known = [t for t in cleanup.known_tasks(url=DSN) if t.task_id == task_with_everything]
        caplog.set_level(logging.INFO, logger="clickup.cleanup")

        cleanup._remove(known[0], 3, None, cleanup.CleanupReport(), url=DSN)

        [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("removed ")]
        assert "A task with everything" not in line
        assert f"https://app.clickup.com/t/{task_with_everything}?description" in line


@needs_db
class TestATaskWithOnlyReferences:
    """Reopened, which empties its index, then deleted. Found in a live stress
    run: nothing ever checked it again, so its file stayed live in the
    reference table and `/attachment` kept offering it."""

    TASK = "cleanup-reference-only-task"

    @pytest.fixture
    def task(self, monkeypatch):
        from attachments import store as reference_store
        from attachments.model import Reference, TaskFacts

        facts = TaskFacts(
            task_id=self.TASK, task_url=f"https://app.clickup.com/t/{self.TASK}",
            task_name="Reopened then deleted", list_id="l", list_name="l",
        )
        reference = Reference(
            reference_id=f"{self.TASK}-ref", task_id=self.TASK, task_url=facts.task_url,
            task_name=facts.task_name, list_id="l", list_name="l", kind="file",
            provider="clickup", title="settings.json", url="https://files.example/settings.json",
            extension="json", mimetype="", size_bytes=1, found_in="attachments",
        )
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (self.TASK,))
            conn.commit()
        reference_store.sync_task(facts, [reference], comments_seen=True, url=DSN)

        # Only this task. The real database holds real tasks, and a fake
        # client that answers 404 for everything must not count misses on them.
        real = cleanup.known_tasks
        monkeypatch.setattr(
            cleanup, "known_tasks",
            lambda **kw: [t for t in real(**kw) if t.task_id == self.TASK],
        )

        yield self.TASK

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (self.TASK,))
            conn.commit()

    class Gone:
        def get_task(self, task_id):
            raise response(404)

    class Alive:
        def get_task(self, task_id):
            return {"id": task_id}

    def reference_counters(self) -> tuple[int, datetime | None, int]:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT max(consecutive_missing), min(first_missing_at), count(*) "
                "FROM task_attachments WHERE task_id = %s",
                (self.TASK,),
            )
            return cur.fetchone()

    def test_the_sweep_sees_it(self, task):
        [known] = cleanup.known_tasks(url=DSN)
        assert known.task_id == task and known.reference_only

    def test_one_miss_is_counted_on_its_references_and_nothing_goes(self, task):
        report = cleanup._sweep(self.Gone(), url=DSN)
        misses, first, rows = self.reference_counters()
        assert (report.missing, misses, rows) == (1, 1, 1)
        assert first is not None
        assert report.tasks_removed == 0

    def test_three_misses_across_the_window_remove_it(self, task, monkeypatch):
        monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0)
        long_ago = datetime.now(timezone.utc) - timedelta(hours=100)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE task_attachments SET consecutive_missing = 2, first_missing_at = %s "
                "WHERE task_id = %s",
                (long_ago, self.TASK),
            )
            conn.commit()

        report = cleanup._sweep(self.Gone(), url=DSN)

        assert report.tasks_removed == 1 and report.references_removed == 1
        assert self.reference_counters()[2] == 0

    def test_three_misses_inside_the_window_do_not(self, task):
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE task_attachments SET consecutive_missing = 2, "
                "first_missing_at = now() - interval '1 hour' WHERE task_id = %s",
                (self.TASK,),
            )
            conn.commit()

        report = cleanup._sweep(self.Gone(), url=DSN)

        assert report.tasks_removed == 0 and self.reference_counters()[2] == 1

    def test_a_task_that_answers_clears_its_counters(self, task):
        cleanup._sweep(self.Gone(), url=DSN)
        cleanup._sweep(self.Alive(), url=DSN)
        misses, first, _ = self.reference_counters()
        assert (misses, first) == (0, None)

    def test_an_indexed_task_is_not_listed_twice(self, task, indexed_task, monkeypatch):
        """A task with inventory rows keeps its counters there, not on its
        references, so it must never appear as reference-only too."""
        from attachments import store as reference_store
        from attachments.model import Reference, TaskFacts

        facts = TaskFacts(task_id=indexed_task, task_url=f"https://app.clickup.com/t/{indexed_task}",
                          task_name="A test task", list_id="l", list_name="l")
        reference = Reference(
            reference_id=f"{indexed_task}-ref", task_id=indexed_task, task_url=facts.task_url,
            task_name="A test task", list_id="l", list_name="l", kind="file", provider="clickup",
            title="t.json", url="https://files.example/t.json", extension="json",
            mimetype="", size_bytes=1, found_in="attachments",
        )
        reference_store.sync_task(facts, [reference], comments_seen=True, url=DSN)
        try:
            monkeypatch.undo()  # the whole table, not just this class's task
            listed = [t for t in cleanup.known_tasks(url=DSN) if t.task_id == indexed_task]
            assert [t.reference_only for t in listed] == [False]
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (indexed_task,))
                conn.commit()


@needs_db
class TestForgettingOldRemovals:
    """A marked row is kept so a re-upload revives it and last month's question
    still has an answer. Kept is not kept forever, and until this nothing ever
    cleared them."""

    def add_reference(self, task: str, title: str, removed_days_ago: int | None):
        from attachments import store as reference_store
        from attachments.model import Reference, TaskFacts

        facts = TaskFacts(
            task_id=task, task_url=f"https://app.clickup.com/t/{task}",
            task_name="t", list_id="l", list_name="l",
        )
        reference = Reference(
            reference_id=f"{task}-{title}", task_id=task, task_url=facts.task_url,
            task_name="t", list_id="l", list_name="l", kind="file", provider="clickup",
            title=title, url=f"https://files.example/{title}", extension="xlsx",
            mimetype="", size_bytes=1, found_in="attachments",
        )
        reference_store.sync_task(facts, [reference], comments_seen=True, url=DSN)

        if removed_days_ago is not None:
            when = datetime.now(timezone.utc) - timedelta(days=removed_days_ago)
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE task_attachments SET removed_at = %s WHERE reference_id = %s",
                    (when, reference.reference_id),
                )
                conn.commit()

    def titles(self, task: str) -> set[str]:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("SELECT title FROM task_attachments WHERE task_id = %s", (task,))
            return {row[0] for row in cur.fetchall()}

    @pytest.fixture
    def rows(self):
        task = "forget-retention-task"
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (task,))
            conn.commit()

        self.add_reference(task, "live.xlsx", None)
        self.add_reference(task, "removed-yesterday.xlsx", 1)
        self.add_reference(task, "removed-long-ago.xlsx", 400)

        yield task

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (task,))
            conn.commit()

    def test_only_the_ones_past_the_retention_go(self, rows, monkeypatch):
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 90)
        report = cleanup.CleanupReport()

        cleanup._forget_old_references(report, url=DSN)

        assert self.titles(rows) == {"live.xlsx", "removed-yesterday.xlsx"}
        assert report.references_forgotten >= 1

    def test_a_live_reference_is_never_forgotten_for_being_old(self, rows, monkeypatch):
        """How long a file has been on a task says nothing about whether it
        should stay."""
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 1)
        cleanup._forget_old_references(cleanup.CleanupReport(), url=DSN)

        assert "live.xlsx" in self.titles(rows)

    def test_zero_keeps_them_forever(self, rows, monkeypatch):
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 0)
        report = cleanup.CleanupReport()

        cleanup._forget_old_references(report, url=DSN)

        assert self.titles(rows) == {"live.xlsx", "removed-yesterday.xlsx", "removed-long-ago.xlsx"}
        assert report.references_forgotten == 0

    def test_it_runs_even_when_every_task_was_alive(self, rows, monkeypatch):
        """The purge is housekeeping, not a consequence of a removal, so an
        early return for an empty or healthy workspace must not skip it."""
        monkeypatch.setattr(config, "CLEANUP_ENABLED", True)
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 90)
        monkeypatch.setattr(cleanup, "known_tasks", lambda **kw: [])

        report = cleanup.sweep(url=DSN)

        assert report.tasks_checked == 0
        assert "removed-long-ago.xlsx" not in self.titles(rows)

    def test_the_switch_turns_the_purge_off_too(self, rows, monkeypatch):
        """CLICKUP_CLEANUP_ENABLED=0 means nothing is forgotten, from
        `--cleanup` as much as from the schedule."""
        monkeypatch.setattr(config, "CLEANUP_ENABLED", False)
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 90)

        report = cleanup.sweep(url=DSN)

        assert "removed-long-ago.xlsx" in self.titles(rows)
        assert report.references_forgotten == 0

    def test_the_purge_log_counts_rather_than_names(self, rows, monkeypatch, caplog):
        """A reference's title is routinely the client's name (FR-30)."""
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 90)
        caplog.set_level(logging.INFO, logger="clickup.cleanup")

        cleanup._forget_old_references(cleanup.CleanupReport(), url=DSN)

        assert "forgot" in caplog.text
        assert "removed-long-ago.xlsx" not in caplog.text
