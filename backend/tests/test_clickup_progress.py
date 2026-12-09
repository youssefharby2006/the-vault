"""A full ingest you can watch, stop and resume (2026-09-22).

The checkpoint is a shortcut, never a source of truth: these tests hold that a
resumed run skips exactly what an earlier run settled at the same version, and
nothing else. No network, no database: `sync_once` runs against a fake client
with `process_task` and the cursor patched out.
"""

from __future__ import annotations

import io
import json
import threading

import pytest

from clickup import progress, sync
from clickup.model import Task

from test_clickup_model import task_payload


def task(identifier, updated=1000):
    return Task.parse(task_payload(id=identifier, date_updated=str(updated)))


class FakeClient:
    def __init__(self, tasks):
        self.tasks = tasks

    def finished_tasks_since(self, cursor, *, limit=None, keep=None):
        return list(self.tasks)

    def close(self):
        pass


@pytest.fixture
def quiet_sync(monkeypatch):
    """The pass without its database: cursor, sweeps and credentials faked."""
    monkeypatch.setattr(sync.config, "require_credentials", lambda: None)
    monkeypatch.setattr(sync.inventory, "read_cursor", lambda name: 0)
    monkeypatch.setattr(sync.inventory, "write_cursor", lambda name, position: None)
    monkeypatch.setattr(sync, "_catch_up", lambda client, report, stop: None)
    processed: list[str] = []
    outcome: dict[str, bool] = {}

    def process(task, client, report, parent_names, *, stop=None):
        processed.append(task.id)
        settled = outcome.get(task.id, True)
        if settled:
            report.inserted += 1
            report.chunks_written += 2
        else:
            report.errors.append(f"{task.id}: boom")
        return settled

    monkeypatch.setattr(sync, "process_task", process)
    return processed, outcome


def observer_for(path, stream=None):
    checkpoint = progress.Checkpoint.load(path) or progress.Checkpoint(path=path)
    bar = progress.ProgressBar(stream or io.StringIO(), interactive=False, every_seconds=0)
    return progress.FullIngest(checkpoint, bar), checkpoint


class TestResume:
    def test_a_second_run_skips_what_the_first_settled(self, tmp_path, quiet_sync):
        processed, outcome = quiet_sync
        path = tmp_path / "cp.json"
        tasks = [task("a"), task("b"), task("c")]
        outcome["b"] = False

        first, _ = observer_for(path)
        sync.sync_once(FakeClient(tasks), since=0, observer=first)
        first.finish(stopped=False)
        assert processed == ["a", "b", "c"]
        assert not progress.Checkpoint.load(path).finished, "b failed"

        processed.clear()
        outcome["b"] = True
        second, checkpoint = observer_for(path)
        sync.sync_once(FakeClient(tasks), since=0, observer=second)
        second.finish(stopped=False)
        assert processed == ["b"], "only the failed task is read again"
        assert checkpoint.finished
        assert checkpoint.counts["inserted"] == 3, "counts add up across runs"
        assert checkpoint.runs == 2

    def test_a_task_changed_since_it_was_settled_is_read_again(self, tmp_path, quiet_sync):
        processed, _ = quiet_sync
        path = tmp_path / "cp.json"
        first, _ = observer_for(path)
        sync.sync_once(FakeClient([task("a", 1000)]), since=0, observer=first)
        first.finish(stopped=True)

        processed.clear()
        second, _ = observer_for(path)
        sync.sync_once(FakeClient([task("a", 2000)]), since=0, observer=second)
        assert processed == ["a"]

    def test_a_stop_leaves_the_rest_for_the_next_run(self, tmp_path, quiet_sync):
        processed, _ = quiet_sync
        path = tmp_path / "cp.json"
        stop = threading.Event()
        tasks = [task("a"), task("b"), task("c")]

        original = sync.process_task

        def stop_after_first(task, *a, **k):
            result = original(task, *a, **k)
            stop.set()
            return result

        sync.process_task = stop_after_first
        try:
            first, _ = observer_for(path)
            sync.sync_once(FakeClient(tasks), since=0, observer=first, stop=stop)
            first.finish(stopped=True)
        finally:
            sync.process_task = original
        assert processed == ["a"]

        processed.clear()
        second, checkpoint = observer_for(path)
        sync.sync_once(FakeClient(tasks), since=0, observer=second)
        second.finish(stopped=False)
        assert processed == ["b", "c"]
        assert checkpoint.finished

    def test_without_an_observer_nothing_is_skipped(self, tmp_path, quiet_sync):
        """The poller inside the API passes none, and must behave as before."""
        processed, _ = quiet_sync
        sync.sync_once(FakeClient([task("a"), task("b")]), since=0)
        sync.sync_once(FakeClient([task("a"), task("b")]), since=0)
        assert processed == ["a", "b", "a", "b"]


class TestTheFile:
    def test_it_is_written_atomically_and_reads_back(self, tmp_path):
        path = tmp_path / "nested" / "cp.json"
        checkpoint = progress.Checkpoint(path=path, total=5)
        checkpoint.mark(task("a", 42))
        checkpoint.save()
        assert not path.with_suffix(".json.tmp").exists()
        loaded = progress.Checkpoint.load(path)
        assert loaded.done == {"a": 42} and loaded.total == 5

    @pytest.mark.parametrize("content", ["not json", "[]", json.dumps({"version": 99})])
    def test_an_unreadable_file_is_treated_as_absent(self, tmp_path, content):
        path = tmp_path / "cp.json"
        path.write_text(content, encoding="utf-8")
        assert progress.Checkpoint.load(path) is None


class TestTheBar:
    def test_the_line_says_how_far_and_what_was_written(self):
        bar = progress.ProgressBar(io.StringIO(), interactive=False)
        line = bar.line(
            done=1200, total=3840, counts={"inserted": 812, "comments_written": 540},
            errors=2, rate_per_min=12.0, eta_seconds=13200, width=160,
        )
        assert "1,200/3,840" in line and "31%" in line
        assert "new 812" in line and "threads 540" in line
        assert "err 2" in line and "ETA 3h40m" in line
        assert line.startswith("[") and "#" in line

    def test_a_terminal_redraws_in_place_and_a_log_gets_lines(self):
        terminal = io.StringIO()
        progress.ProgressBar(terminal, interactive=True).show("x")
        assert terminal.getvalue().startswith("\r")
        log = io.StringIO()
        plain = progress.ProgressBar(log, interactive=False, every_seconds=3600)
        plain.show("one", force=True)
        plain.show("two")
        assert log.getvalue() == "one\n", "throttled so a log stays readable"

    def test_the_rate_ignores_the_time_spent_listing(self, tmp_path):
        now = [0.0]
        checkpoint = progress.Checkpoint(path=tmp_path / "cp.json")
        stream = io.StringIO()
        bar = progress.ProgressBar(stream, interactive=False, every_seconds=0)
        observer = progress.FullIngest(checkpoint, bar, clock=lambda: now[0])
        now[0] = 300.0  # five minutes listing
        observer.listed([task("a"), task("b"), task("c")])
        now[0] = 360.0  # one task a minute from here
        observer.task_done(task("a"), True, sync.SyncReport())
        assert "1.0 tasks/min" in stream.getvalue().splitlines()[-1]
        assert "ETA 2m00s" in stream.getvalue().splitlines()[-1]

    def test_a_warning_gets_its_own_line_above_the_bar(self):
        import logging

        terminal = io.StringIO()
        bar = progress.ProgressBar(terminal, interactive=True)
        bar.show("[####] 3/10")
        handler = progress.BarLogHandler(bar)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        handler.emit(logging.makeLogRecord({"levelname": "WARNING", "msg": "careful", "levelno": 30}))
        # The bar pads to the terminal width, so compare line by line.
        lines = terminal.getvalue().split("\n")
        assert lines[0].rstrip().endswith("3/10"), "the bar line is closed first"
        assert lines[1] == "WARNING careful"

    def test_status_reads_the_file(self, tmp_path):
        assert "No full ingest" in progress.status_text(None)
        checkpoint = progress.Checkpoint(path=tmp_path / "cp.json", total=4, runs=1)
        checkpoint.mark(task("a"))
        text = progress.status_text(checkpoint)
        assert "1/4" in text and "in progress or interrupted" in text


class TestWhatCountsAsFinished:
    """Found by review 2026-09-22: a run that never listed was marked finished."""

    def test_a_run_that_failed_before_listing_is_not_finished(self, tmp_path):
        checkpoint = progress.Checkpoint(path=tmp_path / "cp.json")
        checkpoint.mark(task("a"))
        observer = progress.FullIngest(
            checkpoint, progress.ProgressBar(io.StringIO(), interactive=False)
        )
        observer.finish(stopped=False)
        loaded = progress.Checkpoint.load(tmp_path / "cp.json")
        assert not loaded.finished, "the saved progress must survive for a resume"
        assert loaded.done == {"a": 1000}

    def test_a_listing_that_settled_everything_is_finished(self, tmp_path):
        checkpoint = progress.Checkpoint(path=tmp_path / "cp.json")
        observer = progress.FullIngest(
            checkpoint, progress.ProgressBar(io.StringIO(), interactive=False)
        )
        observer.listed([task("a")])
        observer.task_done(task("a"), True, sync.SyncReport())
        observer.finish(stopped=False)
        assert progress.Checkpoint.load(tmp_path / "cp.json").finished
