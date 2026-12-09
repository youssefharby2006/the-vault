"""Removing what Notion no longer has, slowly and only on real evidence.

Two halves, as for ClickUp: what counts as evidence needs no database; what
happens on the third confirmed miss, and that the two connectors' sweeps stay
out of each other's rows in the shared reference table, needs one.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

from attachments import store as reference_store
from attachments.model import Reference, TaskFacts
from clickup import cleanup as clickup_cleanup
from ingestion_pipeline import inventory
from notion import cleanup, config
from notion.client import PageGone

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


@pytest.fixture(autouse=True)
def isolated_locks(monkeypatch, tmp_path):
    from ingestion_pipeline import document as layout
    monkeypatch.setattr(layout, "LOCK_DIR", tmp_path / "locks")


def response(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.notion.com/v1/pages/x")
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(status, request=request))


class TestWhatCountsAsEvidence:
    def test_notion_saying_gone_is_a_confirmed_miss(self):
        assert cleanup.is_confirmed_missing(PageGone("pages/x: object_not_found"))
        assert not cleanup.is_confirmed_missing(response(404))

    @pytest.mark.parametrize("status", [401, 403, 429, 500, 502, 503])
    def test_nothing_else_is(self, status):
        assert not cleanup.is_confirmed_missing(response(status))

    def test_a_timeout_is_not(self):
        assert not cleanup.is_confirmed_missing(httpx.ReadTimeout("slow"))

    def test_a_wrapped_miss_still_counts(self):
        try:
            try:
                raise PageGone("gone")
            except PageGone as err:
                raise RuntimeError("page could not be read") from err
        except RuntimeError as wrapped:
            assert cleanup.is_confirmed_missing(wrapped)


class TestBothConditionsNeverEither:
    def hours_ago(self, hours: float) -> datetime:
        return datetime.now(timezone.utc) - timedelta(hours=hours)

    def test_three_misses_across_the_window_is_ready(self):
        assert cleanup._ready_to_remove(3, self.hours_ago(73))

    def test_three_misses_inside_the_window_is_not(self):
        assert not cleanup._ready_to_remove(3, self.hours_ago(2))

    def test_the_window_alone_is_not_enough(self):
        assert not cleanup._ready_to_remove(2, self.hours_ago(500))

    def test_a_missing_first_stamp_refuses(self):
        assert not cleanup._ready_to_remove(9, None)


# ------------------------------------------------------------------ with a db


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.internal_document_chunks'), to_regclass('public.task_attachments')")
            return all(cur.fetchone())
    except Exception:
        return False


needs_db = pytest.mark.skipif(not database_is_up(), reason="no PostgreSQL with the side tables at TEST_DATABASE_URL")


class GoneSource:
    """Every page is gone, every time."""

    def get_page(self, page_id):
        raise PageGone(page_id)

    def close(self):
        pass


def _reference(page_id: str, url: str) -> Reference:
    return Reference(
        reference_id=f"link:{uuid.uuid4().hex}", task_id=page_id, task_url=f"https://www.notion.so/{page_id}",
        task_name="P", list_id="", list_name="", kind="link", provider="web", title="Web page",
        url=url, found_in="description", origin="notion",
    )


@needs_db
class TestTheSharedReferenceTable:
    @pytest.fixture
    def rows(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", DSN)
        page_id = uuid.uuid4().hex
        task_id = f"t{uuid.uuid4().hex[:8]}"
        page_facts = TaskFacts(task_id=page_id, task_url=f"https://www.notion.so/{page_id}", task_name="P")
        task_facts = TaskFacts(task_id=task_id, task_url=f"https://app.clickup.com/t/{task_id}", task_name="T")
        reference_store.sync_task(page_facts, [_reference(page_id, f"https://example.com/{page_id}")],
                                  comments_seen=True, url=DSN, origin="notion")
        clickup_ref = Reference(**{**_reference(task_id, f"https://example.com/{task_id}").__dict__,
                                   "origin": "clickup", "task_url": task_facts.task_url})
        reference_store.sync_task(task_facts, [clickup_ref], comments_seen=True, url=DSN)
        yield page_id, task_id
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM task_attachments WHERE task_id IN (%s, %s)", (page_id, task_id))
            conn.commit()

    def test_each_sweep_sees_only_its_own_reference_only_rows(self, rows):
        page_id, task_id = rows
        notion_known = {p.page_id for p in cleanup.known_pages(url=DSN)}
        clickup_known = {t.task_id for t in clickup_cleanup.known_tasks(url=DSN)}
        assert page_id in notion_known and task_id not in notion_known
        assert task_id in clickup_known and page_id not in clickup_known
        assert page_id in reference_store.task_ids_known(url=DSN, origin="notion")
        assert page_id not in reference_store.task_ids_known(url=DSN)

    def test_a_reference_only_page_is_removed_only_on_the_third_old_miss(self, rows, monkeypatch):
        page_id, task_id = rows
        monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0.0)
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 0)

        def live(page_ids):
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("SELECT task_id FROM task_attachments WHERE task_id = ANY(%s) AND removed_at IS NULL", (page_ids,))
                return {row[0] for row in cur.fetchall()}

        first = cleanup.sweep(GoneSource(), url=DSN)
        second = cleanup.sweep(GoneSource(), url=DSN)
        assert first.missing >= 1 and second.pages_removed == 0
        assert page_id in live([page_id, task_id]) and task_id in live([page_id, task_id])

        # Age the first miss past the window, then the third miss removes it.
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("UPDATE task_attachments SET first_missing_at = now() - interval '100 hours' WHERE task_id = %s", (page_id,))
            conn.commit()
        third = cleanup.sweep(GoneSource(), url=DSN)
        assert third.pages_removed >= 1
        assert page_id not in live([page_id, task_id])
        # The ClickUp row was never touched by the Notion sweep.
        assert task_id in live([page_id, task_id])


@needs_db
class TestRemovingAnIndexedPage:
    def test_the_third_old_miss_removes_chunks_inventory_and_references(self, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", DSN)
        monkeypatch.setattr(config, "MAX_DELETE_FRACTION", 0.0)
        monkeypatch.setattr(config, "FORGET_REMOVED_AFTER_DAYS", 0)
        page_id = uuid.uuid4().hex
        source_path = f"https://www.notion.so/{page_id}"
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO internal_document_chunks (collection, chunk_id, manifest_path, source_path, source_name,
                   chunk_index, token_count, content, embedding_model, embedding, source_pipeline)
                   VALUES (%s, %s, 'm', %s, 'n', 0, 1, 'text', 'fake', array_fill(0.01::real, ARRAY[2560])::halfvec, 'notion')""",
                (config.COLLECTION, uuid.uuid4().hex, source_path),
            )
            conn.commit()
        inventory.record(collection=config.COLLECTION, source_path=source_path, document_key="k",
                         source_url=source_path, title="P", content_hash="h", chunk_count=1, origin="notion",
                         metadata={"notion_page_id": page_id}, url=DSN)
        try:
            for _ in range(2):
                cleanup.sweep(GoneSource(), url=DSN)
            assert inventory.lookup(config.COLLECTION, source_path, url=DSN) is not None
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("UPDATE ingested_documents SET first_missing_at = now() - interval '100 hours' WHERE source_path = %s", (source_path,))
                conn.commit()
            report = cleanup.sweep(GoneSource(), url=DSN)
            assert report.pages_removed >= 1
            assert inventory.lookup(config.COLLECTION, source_path, url=DSN) is None
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM internal_document_chunks WHERE source_path = %s", (source_path,))
                assert cur.fetchone()[0] == 0
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM internal_document_chunks WHERE source_path = %s", (source_path,))
                cur.execute("DELETE FROM ingested_documents WHERE source_path = %s", (source_path,))
                conn.commit()
