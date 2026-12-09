"""A Google file edited in Google is re-read, though its task never changed.

Found in an edge-case sweep: the poll only fetches a linked file when its task
moves in ClickUp, and editing the file does not move the task, so the index
served the old text indefinitely. Nothing here touches ClickUp or a database.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from clickup import config, sync
from clickup.client import ClickUpStopped
from clickup.sync import SyncReport
from ingestion_pipeline import inventory
from ingestion_pipeline.inventory import DocumentState


def state(task_id: str, kind: str = "linked-google-file", path: str | None = None) -> DocumentState:
    return DocumentState(
        collection=config.COLLECTION,
        source_path=path or f"https://app.clickup.com/t/{task_id}?google=doc",
        document_key=f"k-{task_id}",
        content_hash="h",
        chunk_count=1,
        metadata={"clickup_task_id": task_id, "document_kind": kind},
    )


class Client:
    def __init__(self, missing=()):
        self.missing = set(missing)
        self.reads = []

    def get_task(self, task_id):
        self.reads.append(task_id)
        if task_id in self.missing:
            raise RuntimeError("404")
        return SimpleNamespace(id=task_id)


def run(monkeypatch, states, client, report=None, **kwargs):
    monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", True)
    monkeypatch.setattr(inventory, "least_recently_checked", lambda collection, limit=None, **k: states)
    marked = []
    monkeypatch.setattr(inventory, "mark_checked", lambda collection, path, **k: marked.append(path))
    synced = []
    monkeypatch.setattr(sync, "process_task", lambda task, c, r, parent_names=None, *, stop=None: synced.append(task.id) or True)
    report = report or SyncReport()
    sync.recheck_linked_files(client, report, **kwargs)
    return synced, marked, report


def test_a_task_with_a_linked_file_is_resynced(monkeypatch):
    synced, marked, _ = run(monkeypatch, [state("t1")], Client())
    assert synced == ["t1"]
    assert marked == ["https://app.clickup.com/t/t1?google=doc"]


def test_other_documents_are_left_to_the_poll(monkeypatch):
    synced, _, _ = run(monkeypatch, [state("t1", kind="task-description")], Client())
    assert synced == []


def test_a_task_the_poll_already_visited_is_not_read_twice(monkeypatch):
    report = SyncReport()
    report.tasks_visited.add("t1")
    client = Client()
    synced, _, _ = run(monkeypatch, [state("t1")], client, report=report)
    assert synced == [] and client.reads == []


def test_two_files_on_one_task_resync_it_once(monkeypatch):
    states = [state("t1", path="a"), state("t1", path="b")]
    synced, _, _ = run(monkeypatch, states, Client())
    assert synced == ["t1"]


def test_an_unreadable_task_is_skipped_and_left_first_in_line(monkeypatch):
    synced, marked, _ = run(monkeypatch, [state("gone"), state("t2")], Client(missing={"gone"}))
    assert synced == ["t2"]
    assert "https://app.clickup.com/t/gone?google=doc" not in marked


def test_switched_off_nothing_is_read(monkeypatch):
    monkeypatch.setattr(config, "INGEST_GOOGLE_FILES", False)
    client = Client()
    sync.recheck_linked_files(client, SyncReport())
    assert client.reads == []


def test_a_shutdown_stops_it(monkeypatch):
    stop = threading.Event()
    stop.set()
    synced, _, _ = run(monkeypatch, [state("t1")], Client(), stop=stop)
    assert synced == []


def test_a_stop_while_waiting_on_clickup_ends_it(monkeypatch):
    class Stopping(Client):
        def get_task(self, task_id):
            raise ClickUpStopped("stopped")

    synced, _, _ = run(monkeypatch, [state("t1"), state("t2")], Stopping())
    assert synced == []
