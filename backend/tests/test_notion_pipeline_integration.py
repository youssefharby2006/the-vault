"""Notion lifecycle through real chunking, Ollama, PostgreSQL and retrieval.

Only the Notion source is simulated. Requires explicit TEST_DATABASE_URL plus
the local services checked by test_pipeline_integration; never writes to the
default application database. The shared fixture isolates artifacts and collections.
"""

import asyncio
from dataclasses import replace
import os
import uuid

import psycopg
import pytest

from ingestion_pipeline import embed, inventory
from notion import config, sync
from notion.model import FileBlock, NotionComment
from retrieve.hybrid_retriever import HybridRetriever
from tools.model import VaultSearchRequest
from tools.vault_search import VaultSearch
from test_notion_sync import FakeSource, page
from test_pipeline_integration import DSN, SKIP, sandbox as pipeline_sandbox

sandbox = pipeline_sandbox
pytestmark = pytest.mark.skipif(
    SKIP is not None or not os.environ.get("TEST_DATABASE_URL"),
    reason=SKIP or "explicit TEST_DATABASE_URL required",
)


def test_notion_body_upload_discussion_and_status_lifecycle(sandbox, monkeypatch):
    collection = sandbox
    comments_collection = collection + "_comments"
    cursor = collection + "_cursor"
    current = page(uuid.uuid4().hex, title="Synthetic Notion integration probe")
    upload = FileBlock(uuid.uuid4().hex, "probe.txt", "https://example.org/probe.txt")
    source = FakeSource(
        [current],
        bodies={current.id: "Omar must review the sales report by Friday.\n\n"
                "Reference: https://example.org/probe-reference"},
        files={current.id: [upload]},
        downloads={f"fresh://{upload.block_id}": b"The approved pilot budget is 48200 EGP."},
    )
    discussion = NotionComment("c1", "d1", "The team approved the pilot review.", "u1", 1000)
    monkeypatch.setattr(source, "comments_for", lambda _: [discussion])
    for name, value in {
        "COLLECTION": collection, "COMMENT_COLLECTION": comments_collection,
        "CURSOR_NAME": cursor, "COMMENTS_ENABLED": True, "RECHECK_ENABLED": False,
        "ALLOWED_PARENT_IDS": frozenset({current.parent_id}),
        "BLOCKED_PARENT_IDS": frozenset(), "FINISHED_STATUS_NAMES": frozenset({"done"}),
        "SUPPORTED_EXTENSIONS": frozenset({"txt"}), "IGNORED_COMMENT_AUTHORS": frozenset(),
        "MIN_PAGE_CHARS": 0, "MIN_PARSED_CHARS": 0, "MIN_COMMENT_CHARS": 0,
        "MAX_INGESTS_PER_POLL": 0, "MAX_REMOVALS_PER_POLL": 0,
    }.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(sync.attachments_config, "ENABLED", True)

    embedding_calls = []
    real_embed = embed.embed_text

    def counted_embed(text):
        embedding_calls.append(text)
        return real_embed(text)

    monkeypatch.setattr(embed, "embed_text", counted_embed)

    def poll():
        result = sync.sync_once(source, since=0, catch_up=False)
        assert not result.errors, result.errors
        assert result.failed == 0
        return result

    def rows(sql, params=()):
        with psycopg.connect(DSN) as conn:
            return conn.execute(sql, params).fetchall()

    def documents():
        return rows("SELECT source_path, content, embedding IS NOT NULL, updated_at "
                    "FROM internal_document_chunks WHERE collection=%s ORDER BY source_path, chunk_index",
                    (collection,))

    def comments():
        return rows("SELECT content FROM task_comments WHERE collection=%s", (comments_collection,))

    def references():
        return rows("SELECT url FROM task_attachments WHERE origin='notion' "
                    "AND task_id=%s AND removed_at IS NULL", (current.id,))

    def search():
        retriever = HybridRetriever(table="notion", collection=collection, expand_queries=False)
        try:
            tool = VaultSearch(retriever, notion_retriever=retriever)
            return asyncio.run(tool.run(VaultSearchRequest(
                "When must Omar review the sales report?", source="notion",
                task_id=current.id, top_k=10,
            )))
        finally:
            retriever.close()

    def revise(**changes):
        nonlocal current
        current = replace(current, last_edited_ms=current.last_edited_ms + 1000, **changes)
        source.pages[current.id] = current

    try:
        first = poll()
        assert first.inserted == 2 and first.comments_written == 1
        initial = documents()
        assert {row[0] for row in initial} == {current.url, f"{current.url}?file={upload.block_id}"}
        assert all(row[2] for row in initial) and comments() and references()
        assert any("Friday" in chunk.text for chunk in search())

        # A repeat scan must not embed again or rewrite existing chunk rows.
        before = len(embedding_calls)
        last_indexed = rows("SELECT last_indexed FROM ingested_documents "
                            "WHERE collection=%s ORDER BY source_path", (collection,))
        assert poll().unchanged == 2
        assert len(embedding_calls) == before and documents() == initial
        assert rows("SELECT last_indexed FROM ingested_documents "
                    "WHERE collection=%s ORDER BY source_path", (collection,)) == last_indexed

        # An interrupted read preserves the old version and holds the cursor.
        source.bodies[current.id] = source.bodies[current.id].replace("Friday", "Monday")
        revise()
        source.fail_render.add(current.id)
        failed = sync.sync_once(source, since=0, catch_up=False)
        assert failed.errors and failed.cursor_after == failed.cursor_before
        assert documents() == initial
        source.fail_render.clear()
        updated = poll()
        assert updated.replaced == 1 and updated.unchanged == 1
        assert "Friday" not in " ".join(row[1] for row in documents())
        hits = search()
        assert any("Monday" in chunk.text for chunk in hits)
        assert all("Friday" not in chunk.text for chunk in hits)

        # Unfinished pages withdraw body/uploads but keep discussions/references.
        revise(status_name="Not started")
        assert poll().removed == 2
        assert documents() == [] and search() == []
        assert inventory.lookup(collection, current.url) is None
        assert inventory.lookup(collection, f"{current.url}?file={upload.block_id}") is None
        assert comments() and references()

        revise(status_name="Done")
        assert poll().inserted == 2 and documents()
        assert any("Monday" in chunk.text for chunk in search())

        # Scope withdrawal applies even with new comments/references disabled.
        monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset({"b" * 32}))
        monkeypatch.setattr(config, "COMMENTS_ENABLED", False)
        monkeypatch.setattr(sync.attachments_config, "ENABLED", False)
        poll()
        assert not documents() and not comments() and not references()
        assert rows("SELECT source_path FROM ingested_documents WHERE collection=ANY(%s)",
                    ([collection, comments_collection],)) == []
    finally:
        with psycopg.connect(DSN) as conn:
            conn.execute("DELETE FROM task_comments WHERE collection=%s", (comments_collection,))
            conn.execute("DELETE FROM ingested_documents WHERE collection=%s", (comments_collection,))
            conn.execute("DELETE FROM task_attachments WHERE origin='notion' AND task_id=%s", (current.id,))
            conn.execute("DELETE FROM sync_cursors WHERE name=%s", (cursor,))
