"""The connector against payloads this workspace actually returned.

Answers the three questions that matter for going live:

    are duplicates re-ingested?          no, and the second poll does no work
    are subtasks handled correctly?      yes, as documents in their own right
    are updates removed and re-ingested? yes, and the old text leaves the index

The HTTP transport is faked; everything else is real, including auto-embed,
Ollama and PostgreSQL for the tests in TestRealEndToEnd. Fixtures are verbatim
from the workspace.
"""

from __future__ import annotations

import copy
import os
import shutil
import uuid

import psycopg
import pytest

from clickup import config as clickup_config
from clickup import documents as documents_module
from clickup.model import Task
from clickup.sync import sync_once
from ingestion_pipeline import document as layout
from ingestion_pipeline import inventory

from fixtures.clickup_payloads import (
    CLOSED_WITH_CONTENT,
    FMS_STATUSES,
    PARENT_DONE_TYPE,
    SOLVE_STATUSES,
    SUBTASK_NESTED,
    SUBTASK_TOP_LEVEL,
)

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434")


# --------------------------------------------------------------- status rules


class TestStatusesInThisWorkspace:
    """One rule cannot serve both lists, which is why the rule is configurable."""

    def test_only_closed_is_finished_by_default(self, monkeypatch):
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_TYPES", frozenset({"closed"}))
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_NAMES", frozenset())

        finished = {
            name
            for name, kind in SOLVE_STATUSES + FMS_STATUSES
            if Task.parse({"id": "x", "status": {"status": name, "type": kind}}).is_finished
        }
        assert finished == {"Closed"}

    def test_widening_to_type_done_would_ingest_cancelled_work(self, monkeypatch):
        """The reason the default is not `done`: in the SOLVE list it covers
        `qa`, `client qa` and `cancelled`."""
        monkeypatch.setattr(
            clickup_config, "FINISHED_STATUS_TYPES", frozenset({"closed", "done"})
        )
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_NAMES", frozenset())

        finished = {
            name
            for name, kind in SOLVE_STATUSES
            if Task.parse({"id": "x", "status": {"status": name, "type": kind}}).is_finished
        }
        assert "cancelled" in finished and "qa" in finished

    def test_naming_done_opts_in_one_list_without_the_others(self, monkeypatch):
        """The precise tool. FMS's terminal state is named `done`; the SOLVE
        list's `cancelled` shares its type but not its name."""
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_TYPES", frozenset({"closed"}))
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_NAMES", frozenset({"done"}))

        finished = {
            name
            for name, kind in SOLVE_STATUSES + FMS_STATUSES
            if Task.parse({"id": "x", "status": {"status": name, "type": kind}}).is_finished
        }
        assert finished == {"Closed", "done"}
        assert "cancelled" not in finished


# ------------------------------------------------------------------- subtasks


class TestSubtasks:
    @pytest.fixture(autouse=True)
    def scope(self, monkeypatch):
        monkeypatch.setattr(clickup_config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(clickup_config, "BLOCKED_LIST_IDS", frozenset())
        monkeypatch.setattr(clickup_config, "MIN_DESCRIPTION_CHARS", 500)
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_NAMES", frozenset({"done"}))

    def test_a_subtask_is_recognised_as_one(self):
        subtask = Task.parse(SUBTASK_TOP_LEVEL)
        assert subtask.is_subtask
        assert subtask.parent_id == "868hrw2mr"

    def test_a_subtask_is_a_document_in_its_own_right(self):
        """Different task, different identity, so it takes the insert path
        rather than colliding with or replacing its parent."""
        parent = Task.parse(with_description(PARENT_DONE_TYPE))
        subtask = Task.parse(with_description(SUBTASK_TOP_LEVEL))

        parent_doc = documents_module.description_document(parent)
        subtask_doc = documents_module.description_document(subtask)

        assert parent_doc.source_path != subtask_doc.source_path
        assert parent_doc.key != subtask_doc.key
        assert subtask_doc.metadata["clickup_parent_id"] == "868hrw2mr"
        assert subtask_doc.metadata["clickup_is_subtask"] is True

    def test_a_subtask_carries_its_list_when_fetched_as_a_task(self):
        """Which is how the poller sees it: /team/{id}/task?subtasks=true and
        GET /task/{id} both return it as a top-level object."""
        assert Task.parse(SUBTASK_TOP_LEVEL).list_id == "901113303650"

    def test_the_nested_shape_degrades_instead_of_crashing(self):
        """Inside the parent's `subtasks` array, list/folder/space are all null.
        The poller never reads that shape, but it must not be a crash if it does."""
        subtask = Task.parse(SUBTASK_NESTED)
        assert subtask is not None
        assert subtask.list_id == ""
        assert subtask.is_subtask

    def test_a_nested_subtask_is_excluded_by_an_allowlist(self, monkeypatch):
        """The consequence of that null list, stated rather than discovered
        later: an allowlist cannot match a task with no list id."""
        monkeypatch.setattr(
            clickup_config, "ALLOWED_LIST_IDS", frozenset({"901113303650"})
        )
        eligible, reason = documents_module.task_is_eligible(
            Task.parse(with_description(SUBTASK_NESTED))
        )
        assert not eligible and "not in scope" in reason

    def test_the_real_fms_tree_produces_nothing_because_it_has_no_content(self):
        """True of this workspace today: the parent and every subtask carry an
        empty description and no attachments."""
        for payload in (PARENT_DONE_TYPE, SUBTASK_TOP_LEVEL):
            eligible, reason = documents_module.task_is_eligible(Task.parse(payload))
            assert not eligible
            assert "description" in reason


def with_description(payload: dict, body: str | None = None) -> dict:
    """The same real task, carrying a report. Structure real, prose synthetic."""
    clone = copy.deepcopy(payload)
    clone["markdown_description"] = body or (
        "## Summary\n\n"
        "The build is complete and the site is live. Every template was migrated "
        "from the legacy theme, the blog was moved across with its redirects "
        "intact, and the forms are posting into the portal as expected. The "
        "tracking code is present on every template including the blog listing "
        "and post detail pages.\n\n"
        "## Verification\n\n"
        "A test submission was made against each live form and every one landed "
        "on the corresponding contact record. Redirects were checked against the "
        "full inventory of legacy URLs exported before the cutover, and the "
        "sitemap was resubmitted afterwards.\n\n"
        "## Outstanding\n\n"
        "Two redirects from the legacy blog still resolve to the holding page and "
        "need repointing once the client confirms the target URLs. Neither is "
        "linked from navigation, so they are low traffic.\n"
    )
    return clone


# ----------------------------------------------------------------- end to end


def _ready() -> str | None:
    if shutil.which("auto-embed") is None:
        return "auto-embed is not on PATH"
    try:
        import httpx

        httpx.get(f"{OLLAMA}/api/tags", timeout=3).raise_for_status()
    except Exception:
        return f"no Ollama at {OLLAMA}"
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.ingested_documents')")
            if cur.fetchone()[0] is None:
                return "inventory.sql has not been applied"
    except Exception:
        return "no PostgreSQL"
    return None


SKIP = _ready()


class FakeClient:
    """Serves real payloads. Counts calls, so 'did nothing' is provable."""

    def __init__(self, payloads: list[dict]):
        self.payloads = {p["id"]: p for p in payloads}
        self.task_reads = 0

    def finished_tasks_since(self, cursor_ms, *, limit=None, keep=None):
        tasks = [
            task
            for payload in self.payloads.values()
            if (task := Task.parse(payload)) and task.is_finished
            and task.date_updated > cursor_ms
        ]
        tasks.sort(key=lambda t: (t.date_updated, t.id))
        return tasks[: limit or None]

    def get_task(self, task_id):
        self.task_reads += 1
        return Task.parse(self.payloads[task_id])

    def close(self):
        pass


@pytest.mark.skipif(SKIP is not None, reason=SKIP or "")
class TestRealEndToEnd:
    @pytest.fixture(autouse=True)
    def sandbox(self, tmp_path, monkeypatch):
        collection = f"test_{uuid.uuid4().hex[:12]}"
        for name in ("FETCHED_DIR", "CHUNK_DIR", "EMBEDDED_DIR", "LEDGER_DIR", "LOCK_DIR"):
            target = tmp_path / name.lower()
            target.mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(layout, name, target)

        monkeypatch.setattr(clickup_config, "COLLECTION", collection)
        monkeypatch.setattr(clickup_config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(clickup_config, "BLOCKED_LIST_IDS", frozenset())
        monkeypatch.setattr(clickup_config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
        monkeypatch.setattr(clickup_config, "require_credentials", lambda: None)
        # The removal tests below depend on a task becoming ineligible, which
        # needs a floor; the default is now none.
        monkeypatch.setattr(clickup_config, "MIN_DESCRIPTION_CHARS", 500)
        monkeypatch.setenv("DATABASE_URL", DSN)

        cursor_name = f"{collection}_cursor"
        monkeypatch.setattr(clickup_config, "CURSOR_NAME", cursor_name)

        self.collection = collection
        yield collection

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM internal_document_chunks WHERE collection = %s", (collection,))
            cur.execute("DELETE FROM ingested_documents WHERE collection = %s", (collection,))
            cur.execute("DELETE FROM sync_cursors WHERE name = %s", (cursor_name,))
            conn.commit()

    def rows(self, source_path=None):
        sql = "SELECT chunk_id, source_path FROM internal_document_chunks WHERE collection = %s"
        params = [self.collection]
        if source_path:
            sql += " AND source_path = %s"
            params.append(source_path)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def test_polling_twice_does_not_re_ingest(self):
        """The question that decides whether this is safe to leave running.
        ClickUp's date_updated moves on every comment, so the same closed task
        reappears in the window constantly."""
        client = FakeClient([CLOSED_WITH_CONTENT])

        first = sync_once(client)
        assert first.inserted == 1
        after_first = self.rows()
        assert after_first

        # Second pass over the same, unchanged task.
        client_two = FakeClient([CLOSED_WITH_CONTENT])
        # Cursor advanced, so nothing is even returned. Rewind it to force the
        # task back into the window, which is what a comment would do.
        inventory.write_cursor(clickup_config.CURSOR_NAME, 0, url=DSN)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sync_cursors SET position = 0 WHERE name = %s",
                (clickup_config.CURSOR_NAME,),
            )
            conn.commit()

        second = sync_once(client_two)

        assert second.unchanged == 1
        assert second.inserted == 0
        assert second.replaced == 0
        assert sorted(self.rows()) == sorted(after_first), "chunks were rewritten"

    def test_a_subtask_is_ingested_beside_its_parent_not_instead_of_it(self):
        parent = with_description(PARENT_DONE_TYPE)
        subtask = with_description(
            SUBTASK_TOP_LEVEL,
            "## Launch notes\n\n"
            "The site went live on the agreed date. DNS was cut over in the "
            "morning and propagation completed within the hour, well inside the "
            "window agreed with the client. Forms, tracking and the blog "
            "redirects were all verified live afterwards against the staging "
            "checklist, and the old host was left running for a further week as "
            "a rollback path.\n\n"
            "## Handover\n\n"
            "Credentials were moved into the shared vault and the client was "
            "walked through publishing a page and editing a form. Recordings of "
            "both walkthroughs are attached to the retainer task.\n",
        )

        report = sync_once(FakeClient([parent, subtask]))

        assert report.inserted == 2
        parent_rows = self.rows("https://app.clickup.com/t/868hrw2mr")
        subtask_rows = self.rows("https://app.clickup.com/t/868jbz9qz")
        assert parent_rows and subtask_rows
        # Distinct documents, neither displacing the other.
        assert not set(r[0] for r in parent_rows) & set(r[0] for r in subtask_rows)

    def test_an_update_removes_the_old_rows_and_re_ingests(self):
        original = CLOSED_WITH_CONTENT
        assert sync_once(FakeClient([original])).inserted == 1

        before = {r[0] for r in self.rows()}
        assert before

        revised = copy.deepcopy(original)
        revised["markdown_description"] = (
            "## Superseded\n\n"
            "This work was rolled back after the client withdrew the gating "
            "requirement. The download link now points at the file directly, as "
            "it did before, and no form is triggered on click.\n\n"
            "## Reason\n\n"
            "The client decided that gating the checklist was suppressing the "
            "downloads the campaign was measured on, and asked for the asset to "
            "be reachable again without a form in the way. The form itself was "
            "left in place and unpublished so it can be re-enabled without "
            "rebuilding it.\n\n"
            "## Follow up\n\n"
            "The campaign report needs restating without the gated-download "
            "metric, since it covers a period during which the gate was live for "
            "only part of the time.\n"
        )
        revised["date_updated"] = "1787334138869"

        report = sync_once(FakeClient([revised]))
        assert report.replaced == 1
        assert report.inserted == 0

        after = {r[0] for r in self.rows()}
        assert after

        # Nothing from the superseded version is still retrievable.
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM internal_document_chunks "
                " WHERE collection = %s AND content LIKE %s",
                (self.collection, "%Acceptance Criteria%"),
            )
            assert cur.fetchone()[0] == 0, "text from the old version survived"

            cur.execute(
                "SELECT count(*) FROM internal_document_chunks "
                " WHERE collection = %s AND content LIKE %s",
                (self.collection, "%withdrew the gating requirement%"),
            )
            assert cur.fetchone()[0] > 0, "the revision was not indexed"


    def test_content_removed_at_the_source_leaves_the_index(self):
        """The half that is easy to miss.

        A task edited down below the content threshold stops being eligible. If
        nothing removed its rows, they would stay retrievable and citable
        forever, describing work that was withdrawn, and no later poll would ever
        look at that task again.
        """
        assert sync_once(FakeClient([CLOSED_WITH_CONTENT])).inserted == 1
        assert self.rows()

        emptied = copy.deepcopy(CLOSED_WITH_CONTENT)
        emptied["markdown_description"] = "Closed, see the retainer task."
        emptied["attachments"] = []
        emptied["date_updated"] = "1787334138869"

        report = sync_once(FakeClient([emptied]))

        assert report.removed == 1
        assert self.rows() == [], "chunks for a withdrawn document survived"
        assert (
            inventory.lookup(
                self.collection, "https://app.clickup.com/t/868ku3qc7", url=DSN
            )
            is None
        )

    def test_a_mass_removal_is_refused_rather_than_performed(self, monkeypatch):
        """A mistyped allowlist should stop the sync, not empty the corpus."""
        assert sync_once(FakeClient([CLOSED_WITH_CONTENT])).inserted == 1
        # A ceiling of 1 against two stale documents. 0 is no ceiling now, so
        # the refusal has to be provoked with a real one.
        monkeypatch.setattr(clickup_config, "MAX_REMOVALS_PER_POLL", 1)
        from ingestion_pipeline.inventory import DocumentState
        real = inventory.documents_by_metadata
        monkeypatch.setattr(
            inventory, "documents_by_metadata",
            lambda *a, **k: real(*a, **k) + [DocumentState(
                collection=self.collection, source_path="https://x/second",
                document_key="k", content_hash="h", chunk_count=1,
            )],
        )

        emptied = copy.deepcopy(CLOSED_WITH_CONTENT)
        emptied["markdown_description"] = "gone"
        emptied["attachments"] = []
        emptied["date_updated"] = "1787334138869"

        report = sync_once(FakeClient([emptied]))

        assert report.removed == 0
        assert self.rows(), "documents were removed despite the ceiling"
        assert any("ceiling" in error for error in report.errors)

    def test_the_png_attachment_is_never_downloaded(self):
        """The real task carries a screenshot. It is not a report."""

        class Loud(FakeClient):
            def download_attachment(self, *a, **k):
                raise AssertionError("a PNG should never be downloaded")

        report = sync_once(Loud([CLOSED_WITH_CONTENT]))
        assert report.inserted == 1
