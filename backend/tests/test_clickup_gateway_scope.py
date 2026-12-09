"""The gateway ingestion scope rules added 2026-09-22.

Measured against the gateway that day: 40 per-client `Admin` lists, a 266-task
spreadsheet import, a Templates space that never closes, a private Scitecs
Operations space, and `done` meaning finished in two spaces and "in review"
in two others. No network beyond httpx's MockTransport, no database.
"""

from __future__ import annotations

import httpx
import pytest

from clickup import config, documents, sync
from clickup.comments import comment_document
from clickup.gateway import GatewayClient
from clickup.model import Comment, Task

from test_clickup_gateway import FOLDERS, SPACES, detail, listing_task
from test_clickup_model import task_payload


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    monkeypatch.setattr(config, "ALLOWED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_IDS", frozenset())
    monkeypatch.setattr(config, "BLOCKED_LIST_NAMES", frozenset({"admin", "imported from spreadsheet"}))
    monkeypatch.setattr(config, "BLOCKED_SPACE_IDS", frozenset({"54026097"}))
    monkeypatch.setattr(config, "TEMPLATE_SPACE_IDS", frozenset({"60294245"}))
    monkeypatch.setattr(config, "REFERENCE_SPACE_IDS", frozenset({"60294245"}))
    monkeypatch.setattr(config, "RESTRICTED_SPACE_IDS", frozenset({"90113843989"}))
    monkeypatch.setattr(config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
    monkeypatch.setattr(config, "MIN_DESCRIPTION_CHARS", 0)
    monkeypatch.setattr(config, "MIN_COMMENT_CHARS", 0)
    monkeypatch.setattr(config, "MIN_EVIDENCE_TIER", "low")


def task(**over):
    return Task.parse(task_payload(**over))


class TestListNames:
    def test_every_clients_admin_list_is_out_by_name(self):
        admin = task(list={"id": "any-id", "name": "Admin"})
        eligible, reason = documents.task_is_eligible(admin)
        assert not eligible and "not in scope" in reason
        assert not documents.task_is_in_scope(admin)

    def test_the_match_is_on_the_whole_name_case_insensitively(self):
        assert documents.list_is_allowed("x", "ADMIN") is False
        assert documents.list_is_allowed("x", "Admin Tasks") is True
        assert documents.list_is_allowed("x", "Imported from Spreadsheet") is False

    def test_an_id_only_caller_is_judged_on_the_id(self):
        assert documents.list_is_allowed("x") is True


class TestFinishedByName:
    def test_done_named_is_finished_whatever_its_type(self):
        assert task(status={"status": "done", "type": "done"}).is_finished

    def test_the_done_type_alone_is_not(self):
        for name in ("approved", "quoted", "rejected", "cancelled", "client qa"):
            assert not task(status={"status": name, "type": "done"}).is_finished, name


class TestReferenceSpaces:
    def test_an_open_template_is_indexable_and_labelled_boilerplate(self):
        template = task(space={"id": "60294245"}, status={"status": "open", "type": "open"})
        assert template.is_indexable
        assert documents.task_is_eligible(template)[0]
        assert documents.sensitivity_for(template) == config.BOILERPLATE_SENSITIVITY

    def test_an_open_task_elsewhere_is_still_not(self):
        assert not task(status={"status": "open", "type": "open"}).is_indexable

    def test_an_archived_template_is_withdrawn(self):
        assert not task(space={"id": "60294245"}, archived=True).is_indexable


class TestRestrictedSpaces:
    def test_scitecs_documents_and_threads_are_labelled_restricted(self):
        scitecs = task(space={"id": "90113843989"}, markdown_description="x" * 40)
        doc = documents.description_document(scitecs)
        assert doc.metadata["clickup_sensitivity"] == "restricted"
        thread = comment_document(
            scitecs,
            [Comment.parse({"id": "c1", "comment_text": "Done and verified.", "user": {"username": "T"}})],
        )
        assert thread.metadata["clickup_sensitivity"] == "restricted"

    def test_the_page_and_inventory_take_the_documents_own_label(self):
        doc = documents.description_document(task(space={"id": "90113843989"}))
        assert sync._sensitivity_of(doc) == "restricted"
        plain = documents.description_document(task())
        assert sync._sensitivity_of(plain) == config.SENSITIVITY


class TestTheDescriptionPage:
    def test_it_says_it_is_the_brief_and_carries_the_checklist(self):
        doc = documents.description_document(
            task(
                markdown_description="Build the enrollment workflow.",
                assignees=[{"username": "Tanya"}],
                checklists=[{"name": "QA", "items": [{"name": "Test enrollment", "resolved": True}]}],
            )
        )
        assert documents.BRIEF_NOTE in doc.markdown
        assert "Assignees: Tanya" in doc.markdown
        assert "- [x] Test enrollment" in doc.markdown
        assert doc.metadata["clickup_assignees"] == ["Tanya"]
        # The note sits between the header and the body, never inside either.
        assert doc.markdown.index("Source:") < doc.markdown.index(documents.BRIEF_NOTE)
        assert doc.markdown.index(documents.BRIEF_NOTE) < doc.markdown.index("Build the")


class TestTheGatewayListing:
    def client(self, tasks):
        lists = {"items": [
            {"id": "li1", "name": "Work Orders", "space_id": "sp1", "folder_id": "fo1"},
            {"id": "tpl", "name": "SEO Best Practices", "space_id": "60294245", "folder_id": "fo1"},
        ]}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/spaces":
                return httpx.Response(200, json=SPACES)
            if path == "/api/folders":
                return httpx.Response(200, json=FOLDERS)
            if path == "/api/lists":
                return httpx.Response(200, json=lists)
            if path == "/api/tasks":
                offset = int(request.url.params.get("offset", 0))
                return httpx.Response(200, json={"items": tasks[offset:offset + 500], "total": len(tasks)})
            if path.startswith("/api/tasks/"):
                return httpx.Response(200, json=detail(path.rsplit("/", 1)[-1]))
            return httpx.Response(404)

        return GatewayClient(
            key="vault_test",
            client=httpx.Client(transport=httpx.MockTransport(handler), base_url="https://gw.invalid"),
        )

    def test_an_open_template_is_listed_and_an_open_work_order_is_not(self):
        client = self.client([
            listing_task("open-wo", status="to do", stype="open"),
            listing_task("tpl-1", status="open", stype="open", list_id="tpl", space_id="60294245"),
            listing_task("done-1", status="done", stype="done"),
        ])
        listed = {t.id for t in client.finished_tasks_since(0)}
        assert listed == {"tpl-1", "done-1"}

    def test_the_listing_carries_who_did_it(self):
        client = self.client([
            listing_task(
                "abc", assignees=[{"username": "Omar", "email": "o@x"}],
                priority={"priority": "urgent"}, time_spent="7200000",
            )
        ])
        (listed,) = client.finished_tasks_since(0)
        assert listed.assignees == ("Omar",)
        assert listed.priority == "urgent" and listed.time_spent_ms == 7_200_000

    def test_filling_in_names_keeps_the_native_fields(self):
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/spaces":
                return httpx.Response(200, json=SPACES)
            if path == "/api/folders":
                return httpx.Response(200, json=FOLDERS)
            if path == "/api/lists":
                return httpx.Response(200, json={"items": [
                    {"id": "li1", "name": "Work Orders", "space_id": "sp1", "folder_id": "fo1"}]})
            body = detail("abc")
            body["raw"]["assignees"] = [{"username": "Tanya"}]
            body["raw"]["time_spent"] = "1800000"
            return httpx.Response(200, json=body)

        client = GatewayClient(
            key="vault_test",
            client=httpx.Client(transport=httpx.MockTransport(handler), base_url="https://gw.invalid"),
        )
        full = client.get_task("abc")
        assert full.list_name == "Work Orders" and full.folder_name == "VF"
        assert full.assignees == ("Tanya",) and full.time_spent_ms == 1_800_000
