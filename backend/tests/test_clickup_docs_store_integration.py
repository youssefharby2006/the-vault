"""Rows of Docs no task links to, against a real PostgreSQL.

The rows these tests write are removed afterwards. Every call passes the Doc
rows already live back in, read right before the call, so the shared
database's real Docs gain no misses from a test.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

from attachments import store
from attachments.model import Reference, TaskFacts
from clickup import cleanup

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


def workspace_doc(doc_id: str, *, task_id: str = "") -> Reference:
    return Reference(
        reference_id=f"doc:{doc_id}", task_id=task_id,
        task_url=f"https://app.clickup.com/t/{task_id}" if task_id else "", task_name="",
        list_id="", list_name="", kind="link", provider="clickup_doc", title="Doc",
        url=f"https://app.clickup.com/1/docs/{doc_id}", found_in="workspace",
    )


def live_docs(*leave_out: Reference) -> list[Reference]:
    mine = {item.reference_id for item in leave_out}
    return [
        row for row in store.all_references(url=DSN)
        if row.found_in == "workspace" and row.reference_id not in mine
    ]


def sync(*references: Reference, leave_out: tuple[Reference, ...] = ()):
    return store.sync_workspace_docs(
        [*live_docs(*references, *leave_out), *references], listed=True, url=DSN
    )


def misses_of(doc: Reference, missing) -> list[int]:
    return [item.misses for item in missing if item.reference_id == doc.reference_id]


@pytest.fixture
def prefix():
    value = f"test{uuid.uuid4().hex[:8]}"
    yield value
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM task_attachments WHERE reference_id LIKE %s OR task_id LIKE %s",
            (f"doc:{value}%", f"{value}%"),
        )
        conn.commit()


class TestDocsNoTaskLinks:
    def test_a_missing_doc_stays_openable_and_counts_misses(self, prefix):
        doc = workspace_doc(f"{prefix}a")
        diff, _ = sync(doc)
        assert diff.added == 1

        _, missing = sync(leave_out=(doc,))
        assert misses_of(doc, missing) == [1]
        [row] = store.find_reference(doc.url, url=DSN)
        assert row.removed_at is None, "still openable until confirmed gone"

        _, missing = store.sync_workspace_docs([], listed=False, url=DSN)
        assert missing == [], "an empty or failed listing counts nothing"

        sync(doc)
        _, missing = sync(leave_out=(doc,))
        assert misses_of(doc, missing) == [1], "a Doc that comes back starts again"

    def test_a_confirmed_gone_doc_is_deleted_outright(self, prefix):
        doc = workspace_doc(f"{prefix}g")
        sync(doc)
        assert store.delete_workspace_docs([doc.reference_id], url=DSN) == [doc.reference_id]
        assert store.find_reference(doc.url, url=DSN) == []

    def test_a_doc_a_task_links_has_only_the_tasks_row(self, prefix):
        doc = workspace_doc(f"{prefix}l")
        sync(doc)
        task = TaskFacts(task_id=f"{prefix}task", task_url=f"https://app.clickup.com/t/{prefix}task")
        link = Reference(
            reference_id=f"link:{prefix}", task_id=task.task_id, task_url=task.task_url,
            task_name="", list_id="", list_name="", kind="link", provider="clickup_doc",
            title="ClickUp Doc", url=doc.url, found_in="description",
        )
        store.sync_task(task, [link], comments_seen=True, url=DSN)

        sync(doc)

        [row] = store.find_reference(doc.url, url=DSN)
        assert (row.task_id, row.url) == (task.task_id, doc.url)

    def test_no_task_level_path_touches_a_doc_row(self, prefix):
        """The cleanup would check task '' and, after three 404s, delete every Doc row."""
        task = TaskFacts(task_id=f"{prefix}t2", task_url=f"https://app.clickup.com/t/{prefix}t2")
        attached = workspace_doc(f"{prefix}d", task_id=task.task_id)
        sync(attached, workspace_doc(f"{prefix}e"))

        known = store.task_ids_known(url=DSN)
        assert "" not in known and task.task_id not in known
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(cleanup.REFERENCE_ONLY_TASKS_SQL, {"collections": cleanup.collections()})
            checked = [row[0] for row in cur.fetchall()]
        assert "" not in checked and task.task_id not in checked
        assert store.sync_task(task, [], comments_seen=True, url=DSN).removed == 0
        assert store.delete_task_references(task.task_id, url=DSN) == []
