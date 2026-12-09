"""A shutdown stops the ClickUp poll in seconds, and loses nothing.

The poll runs on a worker thread, which an asyncio cancel cannot reach, so a
reload mid-poll waited out the whole 30-second shutdown grace period. A stop
between tasks now behaves like the ingest budget: freeze the cursor and defer
the rest. A stop mid-document leaves the task unsettled, which is also a
frozen cursor, and is not an error.

Nothing here touches ClickUp, the database or Ollama.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from clickup import config, sync
from clickup.sync import SyncReport
from ingestion_pipeline import inventory
from ingestion_pipeline.embed import EmbeddingStopped


def task(task_id: str, updated: int):
    return SimpleNamespace(id=task_id, name=task_id, date_updated=updated)


class Client:
    def __init__(self, tasks):
        self.tasks = tasks

    def finished_tasks_since(self, start, *, limit=None, keep=None):
        return list(self.tasks)

    def close(self):
        pass


def quiet_poll(monkeypatch):
    """The poll's surroundings, recorded rather than run."""
    seen = {"processed": [], "rechecked": 0, "cursor": []}
    monkeypatch.setattr(config, "require_credentials", lambda: None)
    monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 100)
    monkeypatch.setattr(inventory, "write_cursor", lambda name, value, **k: seen["cursor"].append(value))

    def process_task(t, client, report, parent_names=None, *, stop=None):
        seen["processed"].append(t.id)
        return True

    def recheck(client, report, *, stop=None):
        seen["rechecked"] += 1

    monkeypatch.setattr(sync, "process_task", process_task)
    monkeypatch.setattr(sync, "recheck_comment_threads", recheck)
    monkeypatch.setattr(sync, "recheck_references", recheck)
    return seen


class TestThePoll:
    def test_a_stop_before_the_poll_defers_every_task(self, monkeypatch):
        seen = quiet_poll(monkeypatch)
        stop = threading.Event()
        stop.set()
        report = sync.sync_once(Client([task("a", 200), task("b", 300)]), stop=stop)
        assert seen["processed"] == []
        assert report.deferred == 2
        assert seen["cursor"] == [], "the cursor passed work nobody did"
        assert seen["rechecked"] == 0, "catch-up work started during shutdown"

    def test_the_cursor_keeps_what_was_done_before_the_stop(self, monkeypatch):
        seen = quiet_poll(monkeypatch)
        stop = threading.Event()

        def process_task(t, client, report, parent_names=None, *, stop=None):
            seen["processed"].append(t.id)
            stop.set()
            return True

        monkeypatch.setattr(sync, "process_task", process_task)
        report = sync.sync_once(Client([task("a", 200), task("b", 300)]), stop=stop)
        assert seen["processed"] == ["a"]
        assert report.deferred == 1
        assert seen["cursor"] == [200]

    def test_a_stop_between_tasks_sharing_a_millisecond_does_not_pass_the_second(self, monkeypatch):
        seen = quiet_poll(monkeypatch)
        stop = threading.Event()

        def process_task(t, client, report, parent_names=None, *, stop=None):
            seen["processed"].append(t.id)
            stop.set()
            return True

        monkeypatch.setattr(sync, "process_task", process_task)
        sync.sync_once(Client([task("a", 200), task("b", 200)]), stop=stop)
        assert seen["processed"] == ["a"]
        assert seen["cursor"] == [199], "a cursor at 200 would hide b for good"

    def test_without_a_stop_every_task_is_processed(self, monkeypatch):
        seen = quiet_poll(monkeypatch)
        sync.sync_once(Client([task("a", 200), task("b", 300)]))
        assert seen["processed"] == ["a", "b"] and seen["rechecked"] == 2


class TestOneTask:
    def test_a_document_stopped_mid_embed_is_unsettled_and_not_an_error(self, monkeypatch):
        full = SimpleNamespace(id="a", name="a")
        client = SimpleNamespace(get_task=lambda task_id: full)
        monkeypatch.setattr(sync, "_comments_for_task", lambda t, c, r: ([], False))
        monkeypatch.setattr(sync, "sync_references", lambda t, comments, r: True)
        monkeypatch.setattr(sync, "task_is_eligible", lambda t: (True, ""))
        monkeypatch.setattr(
            sync, "documents_for",
            lambda *a, **k: SimpleNamespace(
                documents=[SimpleNamespace(source_path="p")], settled=True, retained=set()
            ),
        )
        monkeypatch.setattr(sync, "prune_removed_documents", lambda *a, **k: True)

        def ingest_document(document, *, stop=None):
            raise EmbeddingStopped("stopped at chunk 3/40")

        monkeypatch.setattr(sync, "ingest_document", ingest_document)
        report = SyncReport()

        assert sync.process_task(SimpleNamespace(id="a"), client, report, stop=threading.Event()) is False
        assert report.errors == []


class TestWaitingOnClickUp:
    """A 429 can ask for a minute. Found in a reload storm: every restart
    polls, ClickUp rate-limited the burst, and the next shutdown sat in a
    60-second sleep until its 30-second grace ran out."""

    def client(self, handler, stop):
        import httpx
        from clickup.client import ClickUpClient

        return ClickUpClient(
            token="t", team_id="1", base_url="https://clickup.test",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            per_minute=0, stop=stop,
        )

    def test_a_rate_limit_wait_ends_on_stop(self):
        import time

        import httpx
        import pytest
        from clickup.client import ClickUpStopped

        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        client = self.client(lambda request: httpx.Response(429, headers={"retry-after": "60"}), stop)
        started = time.monotonic()
        with pytest.raises(ClickUpStopped):
            client._get("task/1")
        assert time.monotonic() - started < 5

    def test_the_pacing_wait_ends_on_stop_too(self):
        import time

        import pytest
        from clickup.client import ClickUpStopped, _Pacer

        pacer = _Pacer(per_minute=1)  # one call a minute
        pacer.wait()                  # the first is free
        stop = threading.Event()
        threading.Timer(0.1, stop.set).start()
        started = time.monotonic()
        with pytest.raises(ClickUpStopped):
            pacer.wait(stop)
        assert time.monotonic() - started < 5

    def test_without_a_stop_a_rate_limit_is_still_honoured(self, monkeypatch):
        import httpx
        from clickup import client as client_module

        slept: list[float] = []
        monkeypatch.setattr(client_module.time, "sleep", slept.append)
        calls = iter([httpx.Response(429, headers={"retry-after": "7"}),
                      httpx.Response(200, json={"id": "1"})])
        client = self.client(lambda request: next(calls), None)
        assert client._get("task/1") == {"id": "1"}
        assert 7.0 in slept


class TestTheLoop:
    def test_a_shutdown_reaches_the_poll_on_its_thread(self, monkeypatch):
        seen: dict[str, bool] = {}
        cleanups: list[bool] = []

        def sync_once(*, stop=None):
            seen["stopped"] = stop.wait(5)
            return SyncReport()

        async def cleanup(*a, **k):
            cleanups.append(True)

        monkeypatch.setattr(sync, "sync_once", sync_once)
        monkeypatch.setattr(sync, "_cleanup_if_due", cleanup)

        async def main():
            stop = asyncio.Event()
            asyncio.get_running_loop().call_later(0.05, stop.set)
            # Returns promptly: a loop that ignored the stop would time out.
            await asyncio.wait_for(sync.run_forever(stop), timeout=5)

        asyncio.run(main())

        assert seen["stopped"] is True, "the poll never saw the shutdown"
        assert cleanups == [], "a shutting-down process started more work"
