"""Failures found against the ClickUp feature baseline, beyond happy-path mocks."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
import threading

import psycopg
import pytest

from ingestion_pipeline import embed, inventory
from notion import cleanup, config, sync
from notion.documents import context_header
from notion.model import NotionComment
from test_notion_sync import (
    FakeSource, HEX, OTHER, document, page, pipeline as _pipeline_fixture, state_for,
)

pipeline = _pipeline_fixture


def test_prune_failure_freezes_cursor(monkeypatch, pipeline):
    pipeline["indexed"].append(state_for(document()))
    def fail(*args):
        raise ConnectionError("database unavailable")
    monkeypatch.setattr(sync, "delete_source", fail)
    report = sync.sync_once(FakeSource([page(status="Draft")]))
    assert report.errors and report.cursor_after == report.cursor_before == 0
    assert not pipeline["cursor"]


def test_unfinished_page_discussion_is_still_indexed(monkeypatch, pipeline):
    monkeypatch.setattr(config, "COMMENTS_ENABLED", True)
    monkeypatch.setattr(sync, "_run_comment_stages", lambda *a, **kw: 1)
    source = FakeSource([page(status="Draft")])
    comment = NotionComment(id="c1", discussion_id="d1", text="The deployment window was confirmed.", author_id="u1", created_ms=1000)
    monkeypatch.setattr(source, "comments_for", lambda _: [comment])
    report = sync.sync_once(source)
    assert report.comments_written == 1 and report.inserted == 0
    assert pipeline["recorded"][0]["collection"] == config.COMMENT_COLLECTION


def test_stop_between_documents_does_not_start_next_document(monkeypatch, pipeline):
    halt = threading.Event()
    docs = [document(), document(path=page().url + "?file=second")]
    monkeypatch.setattr(sync, "documents_for", lambda *a: sync.FoundDocuments(docs, True, set()))
    def ingest(*args, **kwargs):
        halt.set()
        return sync.Outcome.INSERTED, 1
    monkeypatch.setattr(sync, "ingest_document", ingest)
    report = sync.sync_once(FakeSource([page()], bodies={HEX: "body"}), stop=halt)
    assert report.inserted == 1 and report.cursor_after == 0


def test_context_names_database_as_project_and_links_parent_page():
    assert "Project: Projects" in context_header(page())
    child = page(parent_type="page_id")
    assert f"Parent: Projects (https://www.notion.so/{child.parent_id})" in context_header(child)


def test_metadata_reaches_embedded_chunks(monkeypatch, tmp_path):
    monkeypatch.setattr(embed, "parse_chunk_file", lambda *a, **kw: [{"content": "body", "metadata": {"header_depth": 1}}])
    monkeypatch.setattr(embed, "embed_text", lambda _: [0.01] * 2560)
    metadata = {"notion_page_id": HEX, "notion_last_edited": 1000, "sensitivity": "client-confidential", "origin": "notion"}
    path = embed.embed_chunk_file(tmp_path / "p-chunks.txt", output_dir=tmp_path, metadata=metadata)
    chunk = json.loads(path.read_text())[0]
    assert chunk["metadata"] == {"header_depth": 1, **metadata}


def test_renaming_a_page_keeps_the_same_document_lock(monkeypatch, pipeline):
    import contextlib
    keys = []
    def lock(key):
        keys.append(key)
        return contextlib.nullcontext()
    monkeypatch.setattr(sync, "document_lock", lock)
    doc = document()
    sync.ingest_document(doc)
    sync.ingest_document(replace(doc, key="notion_renamed_page", title="Renamed"))
    assert keys == [doc.source_path, doc.source_path]


def test_signed_url_is_refreshed_per_retry_without_token_or_url_logging(monkeypatch, caplog):
    import httpx
    from notion.client import NotionClient
    from ingestion_pipeline import retry
    original_client = httpx.Client
    requested = []
    refreshed = []
    def response(request):
        requested.append(str(request.url))
        assert "authorization" not in request.headers
        return httpx.Response(403 if len(requested) == 1 else 200, content=b"text")
    api = original_client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    client = NotionClient(token="private-integration-token", client=api, per_minute=0)
    def block(block_id):
        refreshed.append(block_id)
        return {"type": "file", "file": {"file": {"url": f"https://example.com/file?signature={len(refreshed)}"}}}
    monkeypatch.setattr(client, "get_block", block)
    monkeypatch.setattr(httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(response)))
    monkeypatch.setattr(retry.time, "sleep", lambda _: None)
    try:
        assert client.download_block_file("block-id") == b"text"
    finally:
        api.close()
    assert refreshed == ["block-id", "block-id"] and requested[0] != requested[1]
    assert "signature=" not in caplog.text and "private-integration-token" not in caplog.text


def test_archive_returning_200_counts_as_missing(monkeypatch):
    known = cleanup.KnownPage(HEX)
    monkeypatch.setattr(cleanup, "known_pages", lambda **kw: [known])
    monkeypatch.setattr(cleanup, "_record_miss", lambda *a, **kw: (1, datetime.now(timezone.utc)))
    source = FakeSource([page(archived=True)])
    report = cleanup._check_every_page(source, cleanup.CleanupReport(), url=None, stop=None)
    assert report.missing == 1 and report.alive == report.pages_removed == 0


def _confirmed_gone(monkeypatch, known, removed):
    """Three misses across the window, with the removal recorded not performed."""
    monkeypatch.setattr(cleanup, "known_pages", lambda **kw: known)
    monkeypatch.setattr(
        cleanup, "_record_miss",
        lambda *a, **kw: (3, datetime.now(timezone.utc) - timedelta(hours=100)),
    )
    monkeypatch.setattr(cleanup, "_remove", lambda *a, **kw: removed.append(a))


def test_the_ceiling_still_lets_a_small_index_remove_one_page(monkeypatch):
    """One page out of one was 5.3% and was refused, forever.

    The sweep compared a bare ratio where the ClickUp sweep it mirrors allows
    one removal at any size, so no Notion index under twenty pages could ever
    remove anything, and FR-25 requires removal after three confirmed misses
    across 72 hours. Both now use ingestion_pipeline.deletion.
    """
    monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0.05)
    removed = []
    _confirmed_gone(monkeypatch, [cleanup.KnownPage(HEX)], removed)
    source = FakeSource([page()], gone={HEX})

    report = cleanup._check_every_page(source, cleanup.CleanupReport(), url=None, stop=None)

    assert removed and not report.errors


def test_the_ceiling_still_refuses_to_empty_an_index(monkeypatch):
    """What the ceiling is actually for: a source that 404s for everything."""
    monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0.05)
    ids = [HEX, OTHER, "5f" + "0" * 30]
    removed = []
    _confirmed_gone(monkeypatch, [cleanup.KnownPage(i) for i in ids], removed)
    source = FakeSource([page(page_id=i) for i in ids], gone=set(ids))

    report = cleanup._check_every_page(source, cleanup.CleanupReport(), url=None, stop=None)

    assert report.errors and not removed
    assert "NOTION_MAX_DELETE_FRACTION" in report.errors[0]


DSN = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not DSN, reason="explicit TEST_DATABASE_URL required")
def test_real_inventory_lookup_enables_stale_write_guard(monkeypatch):
    import uuid
    monkeypatch.setenv("DATABASE_URL", DSN)
    doc = document(path="https://www.notion.so/" + uuid.uuid4().hex)
    newer = replace(doc, markdown="newer text", metadata={**doc.metadata, "notion_last_edited": 2000})
    sync._record(newer, config.COLLECTION, 1)
    try:
        monkeypatch.setattr(sync, "document_lock", __import__("contextlib").nullcontext)
        def must_not_write(*a, **kw):
            pytest.fail("an older read reached the write stages")
        monkeypatch.setattr(sync, "_run_stages", must_not_write)
        assert sync.ingest_document(doc) == (sync.Outcome.UNCHANGED, 0)
    finally:
        inventory.forget(config.COLLECTION, doc.source_path)


@pytest.mark.skipif(not DSN, reason="explicit TEST_DATABASE_URL required")
def test_recheck_includes_comments_and_references_without_body(monkeypatch):
    import uuid
    from attachments import store
    from attachments.model import Reference, TaskFacts
    monkeypatch.setenv("DATABASE_URL", DSN)
    comment_id, ref_id = uuid.uuid4().hex, uuid.uuid4().hex
    doc = replace(document(path="https://www.notion.so/" + comment_id + "?comments=1"),
                  metadata={"notion_page_id": comment_id})
    sync._record(doc, config.COMMENT_COLLECTION, 1)
    facts = TaskFacts(task_id=ref_id, task_url="https://www.notion.so/" + ref_id, task_name="test")
    ref = Reference(reference_id="link:" + ref_id, task_id=ref_id, task_url=facts.task_url,
                    task_name="test", list_id="", list_name="", kind="link", provider="web",
                    title="test", url="https://example.com/" + ref_id, found_in="description", origin="notion")
    store.sync_task(facts, [ref], comments_seen=True, origin="notion")
    try:
        assert {comment_id, ref_id} <= set(sync._recheck_candidates(set(), limit=0))
        assert comment_id not in sync._recheck_candidates({comment_id}, limit=0)
        sync._mark_page_checked(comment_id)
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT last_checked FROM ingested_documents WHERE source_path=%s", (doc.source_path,)).fetchone()[0]
    finally:
        inventory.forget(config.COMMENT_COLLECTION, doc.source_path)
        store.delete_task_references(ref_id)
