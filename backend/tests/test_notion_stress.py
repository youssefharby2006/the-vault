"""Adversarial source responses, snapshots and concurrent inventory changes."""

import contextlib
from dataclasses import replace

import httpx
import pytest

from ingestion_pipeline import inventory
from ingestion_pipeline.locks import DocumentBusy
from notion import cleanup, config, sync
from notion.client import NotionClient, NotionError, PageGone
from notion.export import ExportClient, ExportedPage
from test_notion_sync import document, page, pipeline as _pipeline_fixture, state_for

pipeline = _pipeline_fixture


@pytest.fixture(autouse=True)
def isolated_locks(monkeypatch, tmp_path):
    from ingestion_pipeline import document as layout
    monkeypatch.setattr(layout, "LOCK_DIR", tmp_path / "locks")


@pytest.mark.parametrize("body", [b"proxy not found", b"{}", b"[]", b"null", b'{"code":"restricted_resource"}'])
def test_ambiguous_404_never_counts_as_deletion(body):
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(404, content=body)
    )) as transport:
        client = NotionClient(token="test", client=transport, per_minute=0)
        with pytest.raises(httpx.HTTPStatusError) as caught:
            client.get_page(page().id)
        assert not cleanup.is_confirmed_missing(caught.value)


def test_structured_notion_404_is_confirmed():
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(404, json={"code": "object_not_found"})
    )) as transport:
        client = NotionClient(token="test", client=transport, per_minute=0)
        with pytest.raises(PageGone) as caught:
            client.get_page(page().id)
        assert cleanup.is_confirmed_missing(caught.value)


@pytest.mark.parametrize("body", [
    {"results": []}, {"results": [], "has_more": "false"},
    {"results": [None], "has_more": False},
    {"results": [], "has_more": True},
])
def test_incomplete_listing_is_never_authoritative_absence(body):
    with httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=body)
    )) as transport:
        client = NotionClient(token="test", client=transport, per_minute=0)
        with pytest.raises(NotionError):
            client.block_children(page().id)


def test_repeated_pagination_cursor_does_not_return_partial_blocks():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={"results": [], "has_more": True, "next_cursor": "same"},
    ))) as transport:
        client = NotionClient(token="test", client=transport, per_minute=0)
        with pytest.raises(NotionError, match="repeated"):
            client.block_children(page().id)


@pytest.mark.parametrize("status,body", [("Done", "seed content"), ("Done", ""), ("Draft", "old draft")])
def test_export_never_prunes_or_replaces_live_resources(monkeypatch, pipeline, tmp_path, status, body):
    client = ExportClient(tmp_path)
    exported = page(status=status, edited=9000)
    client._pages[exported.id] = ExportedPage(exported, body)
    pipeline["indexed"].append(state_for(document(), metadata={"notion_last_edited": 1000}))
    monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
    monkeypatch.setattr(sync.attachments_config, "ENABLED", True)

    def must_not_touch(*args, **kwargs):
        pytest.fail("an export attempted to reconcile live resources")

    for name in ("_comments_for_page", "prune_removed_documents", "sync_references"):
        monkeypatch.setattr(sync, name, must_not_touch)
    report = sync.sync_once(client, catch_up=False)
    assert not report.errors
    assert not pipeline["stages"] and not pipeline["deleted"]


def test_export_still_seeds_a_missing_body(pipeline, tmp_path):
    client = ExportClient(tmp_path)
    exported = page()
    client._pages[exported.id] = ExportedPage(exported, "seed content")
    report = sync.sync_once(client, catch_up=False)
    assert report.inserted == 1 and not report.errors


def test_export_rechecks_insert_only_under_lock(monkeypatch, pipeline):
    doc = document()
    lookups = iter([None, state_for(document("live content"))])
    monkeypatch.setattr(inventory, "lookup", lambda *args: next(lookups))
    assert sync.ingest_document(doc, insert_only=True) == (sync.Outcome.UNCHANGED, 0)
    assert not pipeline["stages"]


@pytest.mark.parametrize("comments", [False, True])
def test_prune_rechecks_version_with_the_write_lock_held(monkeypatch, pipeline, comments):
    old = page(edited=1000)
    path = old.url + ("?comments=1" if comments else "")
    current = state_for(document(path=path), metadata={"notion_last_edited": 2000})
    pipeline["indexed"].append(current)
    held = []

    @contextlib.contextmanager
    def lock(key):
        held.append(key)
        try:
            yield
        finally:
            held.pop()

    def lookup(collection, source_path):
        assert held == [path]
        return current

    monkeypatch.setattr(sync, "document_lock", lock)
    monkeypatch.setattr(inventory, "lookup", lookup)
    monkeypatch.setattr(sync, "delete_rows", lambda *args, **kwargs: pytest.fail("newer comments deleted"))
    report = sync.SyncReport()
    settled = sync._prune_comments(old, report) if comments else sync.prune_removed_documents(old, set(), report)
    assert settled and not pipeline["deleted"] and report.removed == report.comments_removed == 0


def test_busy_prune_preserves_rows_and_holds_cursor(monkeypatch, pipeline):
    pipeline["indexed"].append(state_for(document()))

    def busy(key):
        raise DocumentBusy(key)

    monkeypatch.setattr(sync, "document_lock", busy)
    from test_notion_sync import FakeSource
    report = sync.sync_once(FakeSource([page(status="Draft")]))
    assert report.errors and not pipeline["deleted"] and not pipeline["cursor"]


def test_concurrent_renamed_writers_keep_the_newest_version(monkeypatch, pipeline, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from ingestion_pipeline.locks import document_lock

    stored = [None]
    writes = []
    docs = [replace(document(f"revision {version}"), key=f"renamed_{version}",
                    metadata={"notion_last_edited": version}) for version in range(1, 65)]
    # Interleave versions rather than accidentally testing already ordered work.
    docs = docs[::2] + list(reversed(docs[1::2]))
    monkeypatch.setattr(sync, "document_lock", lambda key: document_lock(key, lock_dir=tmp_path, timeout=10))
    monkeypatch.setattr(inventory, "lookup", lambda *args: stored[0])

    def record(doc, collection, chunks):
        writes.append(doc.metadata["notion_last_edited"])
        stored[0] = state_for(doc, metadata=doc.metadata)

    monkeypatch.setattr(sync, "_record", record)
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(sync.ingest_document, docs))
    assert all(outcome.is_settled for outcome, _ in results)
    assert stored[0].metadata["notion_last_edited"] == 64
    assert writes == sorted(set(writes))
    assert not list(tmp_path.glob("*.lock"))


def test_large_paginated_block_listing_is_complete():
    requested = []

    def response(request):
        offset = int(request.url.params.get("start_cursor", "0"))
        requested.append(offset)
        end = offset + 100
        return httpx.Response(200, json={
            "results": [{"id": str(i), "type": "paragraph"} for i in range(offset, end)],
            "has_more": end < 10000, "next_cursor": str(end) if end < 10000 else None,
        })

    with httpx.Client(transport=httpx.MockTransport(response)) as transport:
        client = NotionClient(token="test", client=transport, per_minute=0)
        blocks = client.block_children(page().id)
    assert len(blocks) == 10000 and len(requested) == 100
    assert [entry["id"] for entry in blocks] == [str(i) for i in range(10000)]


def test_discovery_visits_every_page_with_the_same_timestamp(monkeypatch, pipeline):
    from test_notion_sync import FakeSource
    pages = [page(f"{i:032x}", edited=1000) for i in range(1, 101)]
    source = FakeSource(pages, bodies={p.id: "body" for p in pages})
    cursor = [0]
    monkeypatch.setattr(inventory, "read_cursor", lambda *args: cursor[0])
    monkeypatch.setattr(inventory, "write_cursor", lambda name, value: cursor.__setitem__(0, value))
    report = sync.sync_once(source)
    assert report.pages_visited == {p.id for p in pages}
    assert cursor[0] == 1000


def test_scoped_ingestion_excludes_nested_pages(monkeypatch):
    from notion.documents import page_is_eligible
    blocked_database = "b" * 32
    monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset({blocked_database}))
    monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset())
    child = replace(page(), parent_type="page_id", parent_id="c" * 32,
                    extra={"ancestor_ids": [blocked_database]})
    assert not page_is_eligible(child)[0]


def test_cleanup_and_reingestion_cannot_overlap(monkeypatch):
    import os
    import uuid
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import psycopg
    from test_notion_sync import FakeSource

    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("explicit TEST_DATABASE_URL required")
    monkeypatch.setenv("DATABASE_URL", dsn)
    page_id = uuid.uuid4().hex
    doc = replace(document(path=f"https://www.notion.so/{page_id}"), page_id=page_id,
                  metadata={"notion_page_id": page_id, "notion_last_edited": 9000})
    sync._record(replace(doc, metadata={**doc.metadata, "notion_last_edited": 1000}), config.COLLECTION, 1)
    with psycopg.connect(dsn) as conn:
        conn.execute("""UPDATE ingested_documents SET consecutive_missing=2,
            first_missing_at=now() - interval '100 hours' WHERE source_path=%s""", (doc.source_path,))
    monkeypatch.setattr(cleanup, "known_pages", lambda **kw: [cleanup.KnownPage(page_id)])
    monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0)
    monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 0)
    monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
    monkeypatch.setattr(sync.attachments_config, "ENABLED", False)
    monkeypatch.setattr(sync, "_run_stages", lambda *a, **kw: 1)
    monkeypatch.setattr(inventory, "read_cursor", lambda *a: 0)
    monkeypatch.setattr(inventory, "write_cursor", lambda *a: None)
    checked, proceed = threading.Event(), threading.Event()
    record_miss = cleanup._record_miss

    def pause_after_evidence(*args, **kwargs):
        result = record_miss(*args, **kwargs)
        checked.set()
        assert proceed.wait(10)
        return result

    monkeypatch.setattr(cleanup, "_record_miss", pause_after_evidence)
    live = FakeSource([page(page_id, edited=9000)], bodies={page_id: "newer live content"})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(cleanup.sweep, FakeSource([], gone={page_id}), url=dsn)
            try:
                assert checked.wait(10)
                deferred = sync.sync_once(live, catch_up=False)
                assert deferred.errors and not live.rendered
                assert inventory.lookup(config.COLLECTION, doc.source_path) is not None
            finally:
                proceed.set()
            assert future.result(timeout=10).pages_removed == 1
        report = sync.sync_once(live, catch_up=False)
        assert not report.errors and report.inserted == 1
        assert inventory.lookup(config.COLLECTION, doc.source_path).metadata["notion_last_edited"] == 9000
    finally:
        proceed.set()
        inventory.forget(config.COLLECTION, doc.source_path)


def test_maintenance_lock_is_shared_across_processes(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from ingestion_pipeline import document as layout
    from notion.maintenance import maintenance_lock

    child = '''
import sys
from pathlib import Path
from ingestion_pipeline import document as layout
from notion.maintenance import maintenance_lock
layout.LOCK_DIR = Path(sys.argv[1])
with maintenance_lock():
    print("acquired")
'''
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    args = [sys.executable, "-c", child, str(layout.LOCK_DIR)]
    with maintenance_lock():
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=20)
        assert result.returncode != 0 and "DocumentBusy" in result.stderr
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and result.stdout.strip() == "acquired"


@pytest.mark.parametrize("export", [False, True])
def test_sync_and_export_hold_lock_before_inventory_or_source_reads(monkeypatch, pipeline, tmp_path, export):
    from test_notion_sync import FakeSource
    from notion.maintenance import maintenance_lock
    client = ExportClient(tmp_path) if export else FakeSource([])

    def forbidden(*args, **kwargs):
        pytest.fail("contending run touched inventory")

    monkeypatch.setattr(inventory, "read_cursor", forbidden)
    with maintenance_lock():
        report = sync.sync_once(client)
        assert report.errors and "deferred" in report.errors[0]


def test_busy_cleanup_does_not_read_or_forget_anything(monkeypatch):
    from notion.maintenance import maintenance_lock

    def forbidden(*args, **kwargs):
        pytest.fail("contending cleanup touched data")

    monkeypatch.setattr(cleanup, "_sweep", forbidden)
    monkeypatch.setattr(cleanup, "_forget_old_references", forbidden)
    with maintenance_lock():
        report = cleanup.sweep()
    assert report.deferred and report.pages_checked == report.pages_removed == 0


@pytest.mark.parametrize("report", [
    cleanup.CleanupReport(deferred=True), cleanup.CleanupReport(stopped=True),
    cleanup.CleanupReport(failed=1), cleanup.CleanupReport(errors=["failure"]),
])
def test_incomplete_cleanup_remains_due(monkeypatch, report):
    import asyncio
    from refresh import config as refresh_config
    monkeypatch.setattr(refresh_config, "window_is_open", lambda now: True)
    monkeypatch.setattr(inventory, "read_cursor", lambda *a: 0)
    monkeypatch.setattr(cleanup, "sweep", lambda **kw: report)
    monkeypatch.setattr(inventory, "write_cursor", lambda *a: pytest.fail("unfinished cleanup marked complete"))
    asyncio.run(sync._cleanup_if_due())


@pytest.mark.parametrize("parent_type,parent_id,allowed,blocked,expected", [
    ("database_id", "a", {"a"}, set(), True),
    ("database_id", "b", {"a"}, set(), False),
    ("database_id", "a", {"a"}, {"a"}, False),
    ("database_id", "a", set(), {"b"}, True),
    ("page_id", "a", {"a"}, set(), False),
    ("page_id", "a", set(), {"b"}, False),
    ("workspace", "", set(), {"b"}, False),
    ("database_id", "", set(), {"b"}, False),
    ("data_source_id", "a", {"a"}, set(), False),
    ("page_id", "a", set(), set(), True),
    ("workspace", "", set(), set(), True),
])
def test_database_scope_contract(monkeypatch, parent_type, parent_id, allowed, blocked, expected):
    from notion.documents import page_in_scope
    monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset(allowed))
    monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset(blocked))
    assert page_in_scope(page(parent_type=parent_type, parent_id=parent_id)) is expected


def test_scope_withdrawal_failure_keeps_cursor_for_retry(monkeypatch, pipeline):
    from test_notion_sync import FakeSource
    monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset({"b" * 32}))

    def fail(*args):
        raise ConnectionError("reference store unavailable")

    monkeypatch.setattr(sync, "withdraw_page_references", fail)
    child = page(parent_type="page_id")
    report = sync.sync_once(FakeSource([child]), catch_up=False)
    assert report.errors and not pipeline["cursor"]


def test_new_scope_withdraws_existing_body_upload_comments_and_references(monkeypatch):
    import os
    import uuid
    import psycopg
    from notion.references import sync_page_references
    from test_notion_sync import FakeSource

    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("explicit TEST_DATABASE_URL required")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset({"b" * 32}))
    monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
    monkeypatch.setattr(sync.attachments_config, "ENABLED", False)
    monkeypatch.setattr(inventory, "read_cursor", lambda *a: 0)
    monkeypatch.setattr(inventory, "write_cursor", lambda *a: None)
    child = page(uuid.uuid4().hex, parent_type="page_id", edited=9000)
    paths = [child.url, child.url + "?file=old", child.url + "?comments=1"]
    tables = ["internal_document_chunks", "internal_document_chunks", "task_comments"]
    collections = [config.COLLECTION, config.COLLECTION, config.COMMENT_COLLECTION]
    try:
        for path, table, collection in zip(paths, tables, collections):
            doc = replace(document(path=path), page_id=child.id,
                          metadata={"notion_page_id": child.id, "notion_last_edited": 1000})
            sync._record(doc, collection, 1)
            with psycopg.connect(dsn) as conn:
                pipeline_column = ", source_pipeline" if table == "internal_document_chunks" else ""
                pipeline_value = ", 'notion'" if table == "internal_document_chunks" else ""
                conn.execute(f"""INSERT INTO {table} (collection, chunk_id, manifest_path,
                    source_path, source_name, chunk_index, token_count, content, embedding_model, embedding{pipeline_column})
                    VALUES (%s, %s, 'm', %s, 'n', 0, 1, 'text', 'fake',
                    array_fill(0.01::real, ARRAY[2560])::halfvec{pipeline_value})""", (collection, uuid.uuid4().hex, path))
        sync_page_references(child, f"https://example.com/{child.id}", [])
        source = FakeSource([child])
        monkeypatch.setattr(source, "comments_for", lambda *a: pytest.fail("excluded discussion fetched"))
        report = sync.sync_once(source, catch_up=False)
        assert not report.errors and not source.rendered
        assert (report.removed, report.comments_removed, report.references_removed) == (2, 1, 1)
        with psycopg.connect(dsn) as conn:
            for table in ("internal_document_chunks", "task_comments", "ingested_documents"):
                assert conn.execute(f"SELECT count(*) FROM {table} WHERE source_path=ANY(%s)", (paths,)).fetchone()[0] == 0
            assert conn.execute("SELECT removed_at IS NOT NULL FROM task_attachments WHERE task_id=%s", (child.id,)).fetchone()[0]
    finally:
        with psycopg.connect(dsn) as conn:
            for table in ("internal_document_chunks", "task_comments", "ingested_documents"):
                conn.execute(f"DELETE FROM {table} WHERE source_path=ANY(%s)", (paths,))
            conn.execute("DELETE FROM task_attachments WHERE task_id=%s", (child.id,))
