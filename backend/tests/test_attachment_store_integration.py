"""The reference table against a real PostgreSQL.

Skipped when no database is reachable. What a fake cannot prove: the diff
inside one transaction, the removed-but-kept row, the comment-scoped removal
guard, and the lookups by id, link and uuid prefix.

    docker compose up -d postgres
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/attachments.sql
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from attachments import store
from attachments.model import Reference, TaskFacts

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.task_attachments')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with attachments.sql applied at TEST_DATABASE_URL",
)

UUID = "3c0bb85f-7bac-4f75-8276-6a44bfa45c29"


def _fresh_task():
    """A task id nobody else is using, cleaned up afterwards."""
    task_id = f"test{uuid.uuid4().hex[:8]}"
    # The list columns are task facts, written from what the poll passes in;
    # the reference rows repeat them only for the join. Both say the same.
    yield TaskFacts(task_id=task_id, task_url=f"https://app.clickup.com/t/{task_id}",
                    task_name="T", list_id="l", list_name="L")
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM task_attachments WHERE task_id = %s", (task_id,))
        conn.commit()


@pytest.fixture
def task():
    yield from _fresh_task()


@pytest.fixture
def other_task():
    yield from _fresh_task()


def ref(task, rid, url, *, found_in="description", provider="google_sheets", kind="link", title="Budget"):
    return Reference(
        reference_id=rid, task_id=task.task_id, task_url=task.task_url, task_name=task.task_name,
        list_id="l", list_name="L", kind=kind, provider=provider, title=title, url=url, found_in=found_in,
    )


class TestDiff:
    def test_add_keep_remove_and_return(self, task):
        sheet = ref(task, f"link:{task.task_id}1", "https://docs.google.com/spreadsheets/d/one")
        loom = ref(task, f"link:{task.task_id}2", "https://www.loom.com/share/two", found_in="comment", provider="loom")

        first = store.sync_task(task, [sheet, loom], comments_seen=True, url=DSN)
        assert (first.added, first.kept, first.removed) == (2, 0, 0)

        second = store.sync_task(task, [sheet], comments_seen=True, url=DSN)
        assert (second.added, second.kept, second.removed) == (0, 1, 1)
        live = store.references_for_task(task.task_id, url=DSN)
        assert [r.reference_id for r in live] == [sheet.reference_id]

        [gone] = [r for r in store.find_reference("https://www.loom.com/share/two", url=DSN) if r.task_id == task.task_id]
        assert gone.removed_at is not None, "removed is marked, never deleted"

        third = store.sync_task(task, [sheet, loom], comments_seen=True, url=DSN)
        assert (third.added, third.kept, third.removed) == (0, 2, 0)
        assert len(store.references_for_task(task.task_id, url=DSN)) == 2

    def test_comment_links_survive_a_pass_that_could_not_read_the_thread(self, task):
        sheet = ref(task, f"link:{task.task_id}1", "https://docs.google.com/spreadsheets/d/one")
        loom = ref(task, f"link:{task.task_id}2", "https://www.loom.com/share/two", found_in="comment", provider="loom")
        store.sync_task(task, [sheet, loom], comments_seen=True, url=DSN)

        diff = store.sync_task(task, [sheet], comments_seen=False, url=DSN)
        assert diff.removed == 0
        assert len(store.references_for_task(task.task_id, url=DSN)) == 2

        diff = store.sync_task(task, [], comments_seen=False, url=DSN)
        assert diff.removed == 1, "the description link is gone; the comment link is unknown and kept"


class TestAReferenceThatMovesTask:
    def test_the_row_follows_its_id_to_the_new_task(self, task, other_task):
        """The upsert refreshed every task column but task_id, so the row kept
        the old task's id under the new task's name and url."""
        file_id = f"{uuid.uuid4()}.xlsx"
        url = f"https://t1.p.clickup-attachments.com/t1/{file_id[:36]}/data.xlsx"

        def on(facts):
            return ref(facts, file_id, url, found_in="attachments", provider="clickup", kind="file", title="data.xlsx")

        store.sync_task(task, [on(task)], comments_seen=True, url=DSN)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("UPDATE task_attachments SET consecutive_missing = 2, first_missing_at = now() "
                        "WHERE reference_id = %s", (file_id,))
            conn.commit()

        store.sync_task(other_task, [on(other_task)], comments_seen=True, url=DSN)

        [moved] = store.references_for_task(other_task.task_id, url=DSN)
        assert moved.reference_id == file_id and moved.task_url == other_task.task_url
        assert store.references_for_task(task.task_id, url=DSN) == []
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("SELECT consecutive_missing, first_missing_at FROM task_attachments "
                        "WHERE reference_id = %s", (file_id,))
            assert cur.fetchone() == (0, None), "a live read makes the old task's misses stale"

        store.sync_task(task, [], comments_seen=True, url=DSN)
        assert [r.reference_id for r in store.references_for_task(other_task.task_id, url=DSN)] == [file_id], (
            "the old task's next sync no longer marks the moved row removed"
        )


class TestLookups:
    def test_a_file_is_found_by_id_by_link_and_by_uuid(self, task):
        file = ref(task, f"{UUID}.xlsx", f"https://t1.p.clickup-attachments.com/t1/{UUID}/data.xlsx",
                   found_in="attachments", provider="clickup", kind="file", title="data.xlsx")
        store.sync_task(task, [file], comments_seen=True, url=DSN)

        for token in (f"{UUID}.xlsx", UUID, f"https://t1.p.clickup-attachments.com/t1/{UUID}/data.xlsx?Signature=x"):
            found = [r for r in store.find_reference(token, url=DSN) if r.task_id == task.task_id]
            assert [r.reference_id for r in found] == [f"{UUID}.xlsx"], token

    def test_task_facts_and_known_tasks(self, task):
        store.sync_task(task, [ref(task, f"link:{task.task_id}1", "https://docs.google.com/spreadsheets/d/one")], comments_seen=True, url=DSN)
        assert store.known_task(task.task_id, url=DSN) == TaskFacts(
            task_id=task.task_id, task_url=task.task_url, task_name="T", list_id="l", list_name="L"
        )
        assert task.task_id in store.task_ids_known(url=DSN)
        assert store.known_task("nope", url=DSN) is None

    def test_all_references_is_live_only(self, task):
        sheet = ref(task, f"link:{task.task_id}1", "https://docs.google.com/spreadsheets/d/one")
        store.sync_task(task, [sheet], comments_seen=True, url=DSN)
        store.sync_task(task, [], comments_seen=True, url=DSN)
        assert not [r for r in store.all_references(url=DSN) if r.task_id == task.task_id]

    def test_mark_opened_records_status_and_never_raises(self, task):
        sheet = ref(task, f"link:{task.task_id}1", "https://docs.google.com/spreadsheets/d/one")
        store.sync_task(task, [sheet], comments_seen=True, url=DSN)
        store.mark_opened(sheet.reference_id, "ok", url=DSN)
        [row] = store.references_for_task(task.task_id, url=DSN)
        assert row.last_open_status == "ok"
        store.mark_opened("does-not-exist", "ok", url=DSN)
