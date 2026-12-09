"""Zero means no limit, at every cap.

Each of these pins a bug that existed for a few minutes while the defaults were
being changed: `len(x) >= 0` is always true, `60 / 0` is not a gap, `size > 0`
matches every attachment, and PostgreSQL's `LIMIT 0` returns nothing. A cap that
reads 0 as "off" has to be checked at every site that reads it.
"""

from __future__ import annotations

import contextlib

import httpx
import pytest
from attachments.model import ReferenceDiff

from clickup import config, sync
from clickup.client import ClickUpClient, _Pacer
from clickup.documents import description_document, eligible_attachments
from clickup.model import Task
from clickup.sync import sync_once
from ingestion_pipeline import inventory
from ingestion_pipeline import retry as retry_module

from test_clickup_model import task_payload


@pytest.fixture(autouse=True)
def unlimited(monkeypatch):
    for name in ("MAX_TASKS_PER_POLL", "MAX_INGESTS_PER_POLL", "MAX_REMOVALS_PER_POLL",
                 "MAX_REQUESTS_PER_MINUTE", "MAX_ATTACHMENT_BYTES",
                 "MIN_DESCRIPTION_CHARS", "MIN_COMMENT_CHARS", "COMMENT_RECHECK_PER_POLL"):
        monkeypatch.setattr(config, name, 0)
    monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "require_credentials", lambda: None)


class TestPacer:
    def test_zero_is_no_gap_not_a_sixty_second_one(self, monkeypatch):
        slept = []
        monkeypatch.setattr("clickup.client.time.sleep", lambda d: slept.append(d))
        pacer = _Pacer(per_minute=0)
        for _ in range(5):
            pacer.wait()
        assert slept == []

    def test_an_explicit_zero_is_not_replaced_by_config(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_REQUESTS_PER_MINUTE", 60)
        client = ClickUpClient(token="t", team_id="1", per_minute=0,
                               client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
        assert client._pacer._min_interval == 0


class TestListing:
    def test_zero_does_not_stop_after_the_first_page(self, monkeypatch):
        monkeypatch.setattr(retry_module.time, "sleep", lambda _: None)
        pages = []

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            if page < 2:
                return httpx.Response(200, json={"tasks": [
                    {"id": f"t{page}-{i}", "status": {"status": "Closed", "type": "closed"},
                     "date_updated": str(i + 1)} for i in range(100)]})
            return httpx.Response(200, json={"tasks": []})

        client = ClickUpClient(token="t", team_id="1", per_minute=0,
                               client=httpx.Client(transport=httpx.MockTransport(handler)))
        tasks = client.finished_tasks_since(0, limit=0)
        assert pages == [0, 1, 2], "a zero limit stopped paging early"
        assert len(tasks) == 200


class TestDownload:
    def test_zero_is_no_ceiling(self, monkeypatch):
        monkeypatch.setattr(retry_module.time, "sleep", lambda _: None)
        big = b"x" * (2 * 1024 * 1024)

        def handler(request):
            if "/task/" in str(request.url):
                return httpx.Response(200, json={
                    "id": "t1", "status": {"status": "Closed", "type": "closed"},
                    "attachments": [{"id": "a1", "title": "r.pdf", "extension": "pdf",
                                     "size": len(big), "url": "https://files/a1"}]})
            return httpx.Response(200, content=big)

        client = ClickUpClient(token="t", team_id="1", per_minute=0,
                               client=httpx.Client(transport=httpx.MockTransport(handler)))
        assert len(client.download_attachment("t1", "a1", max_bytes=0)) == len(big)


class TestDocumentFloors:
    def test_zero_still_requires_a_description(self):
        """`len("") >= 0` is true, which produced a document of only its header."""
        assert description_document(Task.parse(task_payload(markdown_description=""))) is None
        assert description_document(Task.parse(task_payload(markdown_description="   "))) is None

    def test_zero_accepts_any_real_description(self):
        doc = description_document(Task.parse(task_payload(markdown_description="one line")))
        assert doc is not None

    def test_zero_attachment_cap_keeps_a_huge_attachment(self):
        task = Task.parse(task_payload(attachments=[{
            "id": "a1", "title": "huge.pdf", "extension": "pdf",
            "size": 10 * 1024 ** 3, "url": "https://files/a1"}]))
        assert [a.id for a in eligible_attachments(task)] == ["a1"]


class FakeClient:
    def __init__(self, tasks):
        self._tasks = tasks

    def finished_tasks_since(self, cursor_ms, *, limit=None, keep=None):
        assert not limit, "sync_once must pass no limit when the cap is 0"
        return [t for t in self._tasks if t.date_updated > cursor_ms]

    def get_task(self, task_id):
        return next(t for t in self._tasks if t.id == task_id)

    def comments_for(self, task_id):
        return []

    def close(self):
        pass


@pytest.fixture
def pipeline(monkeypatch):
    calls = {"stages": 0, "deleted": []}
    monkeypatch.setattr(sync, "document_lock", lambda key: contextlib.nullcontext())
    monkeypatch.setattr(sync, "parent_name_for", lambda *a, **k: "")
    monkeypatch.setattr(sync, "_run_stages", lambda doc, **_: calls.__setitem__("stages", calls["stages"] + 1) or 1)
    monkeypatch.setattr(sync, "delete_source", lambda dsn, coll, path: calls["deleted"].append(path))
    monkeypatch.setattr(inventory, "lookup", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "record", lambda **kw: None)
    monkeypatch.setattr(inventory, "forget", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "read_cursor", lambda name, **k: 0)
    monkeypatch.setattr(inventory, "write_cursor", lambda *a, **k: None)
    monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "least_recently_checked", lambda *a, **k: [])
    monkeypatch.setattr(inventory, "mark_checked", lambda *a, **k: None)
    # The reference diff and its sweep read the reference table; stubbed so
    # these stay unit tests. Reference behaviour has its own file.
    monkeypatch.setattr(sync, "sync_task_references", lambda task, comments: ReferenceDiff())
    monkeypatch.setattr(sync, "withdraw_task_references", lambda task: ReferenceDiff())
    monkeypatch.setattr(sync.reference_store, "task_ids_known", lambda **k: [])
    return calls


def closed(identifier, updated):
    return Task.parse(task_payload(id=identifier, url=f"https://app.clickup.com/t/{identifier}",
                                   date_updated=updated, markdown_description="x" * 50))


class TestPollCaps:
    def test_zero_task_cap_is_not_reported_as_truncated(self, pipeline):
        """`len(tasks) >= 0` marked every poll truncated."""
        report = sync_once(FakeClient([closed("a", 1), closed("b", 2)]))
        assert report.truncated is False

    def test_zero_ingest_cap_rebuilds_everything_in_one_poll(self, pipeline):
        """`inserted >= 0` froze the cursor before the first task."""
        tasks = [closed(f"t{i}", i + 1) for i in range(40)]
        report = sync_once(FakeClient(tasks))
        assert report.inserted == 40
        assert report.deferred == 0
        assert report.cursor_after == 40

    def test_zero_removal_cap_removes_any_number(self, monkeypatch, pipeline):
        """`0 + n > 0` refused every removal."""
        from ingestion_pipeline.inventory import DocumentState
        stale = [DocumentState(collection="c", source_path=f"https://x/{i}",
                               document_key="k", content_hash="h", chunk_count=1)
                 for i in range(25)]
        monkeypatch.setattr(inventory, "documents_by_metadata", lambda *a, **k: stale)
        # An ineligible task: no description, no attachments, so everything it
        # used to produce is now stale.
        task = Task.parse(task_payload(id="a", url="https://app.clickup.com/t/a",
                                       date_updated=1, markdown_description=""))
        report = sync_once(FakeClient([task]))
        assert report.removed == 25
        assert not any("ceiling" in e for e in report.errors)
