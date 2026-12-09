"""ClickUp Docs as references: recognised, listed, recorded, opened live, never indexed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from attachments import links
from attachments.fetch import CannotOpen, Opener
from attachments.model import Reference, ReferenceDiff, TaskFacts
from attachments.request import AttachmentRequestError, resolve
from attachments.store import DocMiss
from clickup import sync
from clickup.client import ClickUpClient, ClickUpError

WS = "90152645002"
DOC_URL = f"https://app.clickup.com/{WS}/docs/2kyr8cca-1795"


def doc_reference(**changes) -> Reference:
    data = dict(
        reference_id="doc:2kyr8cca-1795", task_id="", task_url="", task_name="",
        list_id="", list_name="", kind="link", provider="clickup_doc",
        title="Sprint 1", url=DOC_URL, found_in="workspace",
    )
    data.update(changes)
    return Reference(**data)


def client_with(handler) -> ClickUpClient:
    return ClickUpClient(
        token="pk_test", team_id=WS, base_url="https://api.test/api/v2",
        client=httpx.Client(transport=httpx.MockTransport(handler)), per_minute=0,
    )


class TestRecognisingADoc:
    @pytest.mark.parametrize("raw", [
        f"https://app.clickup.com/{WS}/docs/2kyr8cca-1795/2kyr8cca-1295",
        f"https://app.clickup.com/{WS}/v/dc/2kyr8cca-1795/2kyr8cca-1295",
        f"https://app.clickup.com/{WS}/docs/2kyr8cca-1795?block=abc#heading",
        DOC_URL,
    ])
    def test_every_spelling_of_one_doc_is_one_address(self, raw):
        assert links.normalize_url(raw) == DOC_URL
        assert links.classify(raw) == ("clickup_doc", "link")
        assert links.clickup_doc_id(raw) == (WS, "2kyr8cca-1795")

    def test_a_task_link_is_still_navigation(self):
        """What the exclusion was written for, and all it now excludes."""
        assert links.classify("https://app.clickup.com/t/86cax8vty") == ("clickup_app", "link")
        assert links.clickup_doc_id("https://app.clickup.com/t/86cax8vty") is None

    def test_a_doc_reference_is_readable(self):
        assert doc_reference().readable


class TestAskingClickUp:
    def test_the_listing_pages_by_cursor_and_leaves_out_deleted_and_archived(self):
        asked = []

        def handler(request):
            assert request.url.path == f"/api/v3/workspaces/{WS}/docs"
            asked.append(dict(request.url.params))
            if "cursor" not in request.url.params:
                return httpx.Response(200, json={
                    "docs": [{"id": "d1", "name": "One"}, {"id": "d2", "deleted": True}],
                    "next_cursor": "c1",
                })
            return httpx.Response(200, json={
                "docs": [{"id": "d3", "name": "Three"}, {"id": "d4", "archived": True}],
                "next_cursor": "",
            })

        docs = client_with(handler).list_docs()

        assert [doc["id"] for doc in docs] == ["d1", "d3"]
        assert asked[1]["cursor"] == "c1"

    def test_a_cursor_sent_twice_is_an_error_not_a_loop(self):
        """Taking part of the workspace for all of it would mark the rest removed."""
        def handler(request):
            return httpx.Response(200, json={"docs": [{"id": "d1"}], "next_cursor": "same"})

        with pytest.raises(ClickUpError):
            client_with(handler).list_docs()

    def test_every_page_comes_back_in_order_nested_included(self):
        def handler(request):
            assert request.url.path == f"/api/v3/workspaces/{WS}/docs/d1/pages"
            assert request.url.params["content_format"] == "text/md"
            return httpx.Response(200, json=[
                {"id": "p1", "name": "Intro", "content": "Hello.", "pages": [
                    {"id": "p2", "name": "Child", "content": "# Child\n\nNested text."},
                ]},
                {"id": "p3", "name": "Gone", "content": "old", "deleted": True},
            ])

        assert client_with(handler).doc_markdown("d1") == (
            "# Intro\n\nHello.\n\n# Child\n\nNested text."
        )


class FakeDocs:
    def __init__(self, text: str = "", error: Exception | None = None):
        self.text, self.error, self.asked = text, error, None

    def doc_markdown(self, doc_id):
        self.asked = doc_id
        if self.error:
            raise self.error
        return self.text


class TestOpeningADoc:
    def test_it_is_read_live_as_markdown(self):
        fake = FakeDocs("# Sprint 1\n\nThe exit criterion is a chosen internal source.")

        parsed = Opener(clickup_client=fake, http=httpx.Client()).open(doc_reference())

        assert "exit criterion" in parsed.content
        assert fake.asked == "2kyr8cca-1795"

    def test_a_deleted_or_hidden_doc_says_so(self):
        request = httpx.Request("GET", "https://api.test")
        response = httpx.Response(403, request=request)
        fake = FakeDocs(error=httpx.HTTPStatusError("403", request=request, response=response))

        with pytest.raises(CannotOpen, match="no longer exists in ClickUp"):
            Opener(clickup_client=fake, http=httpx.Client()).open(doc_reference())

    def test_without_a_token_it_says_so(self):
        with pytest.raises(CannotOpen, match="no ClickUp token"):
            Opener(http=httpx.Client()).open(doc_reference())

    def test_an_empty_doc_is_not_taken_for_one_with_nothing_relevant(self):
        with pytest.raises(CannotOpen, match="empty Doc"):
            Opener(clickup_client=FakeDocs("   "), http=httpx.Client()).open(doc_reference())


class TestTheDocSweep:
    @pytest.fixture(autouse=True)
    def switched_on(self, monkeypatch):
        monkeypatch.setattr(sync.attachments_config, "ENABLED", True)
        monkeypatch.setattr(sync.config, "DOCS_ENABLED", True)

    def test_every_listed_doc_is_recorded_and_a_task_parent_is_kept(self, monkeypatch):
        seen = {}

        def record(references, **kwargs):
            seen["references"], seen["kwargs"] = references, kwargs
            return ReferenceDiff(added=len(references)), []

        monkeypatch.setattr(sync.reference_store, "sync_workspace_docs", record)

        class Client:
            def list_docs(self):
                return [
                    {"id": "d1", "name": "PRD", "workspace_id": int(WS),
                     "parent": {"id": "901511536774", "type": 4}},
                    {"id": "d2", "name": "Product Brief", "workspace_id": int(WS),
                     "parent": {"id": "86caxe0u6", "type": 1}},
                    {"id": "d3", "name": "", "workspace_id": int(WS),
                     "parent": {"id": "901524674601", "type": 6}},
                ]

        report = sync.SyncReport()
        sync.sync_workspace_docs(Client(), report)

        references = {item.reference_id: item for item in seen["references"]}
        assert set(references) == {"doc:d1", "doc:d2", "doc:d3"}
        assert references["doc:d1"].task_id == ""
        assert references["doc:d1"].url == links.doc_url(WS, "d1")
        assert references["doc:d2"].task_id == "86caxe0u6", "a Doc on a task belongs to it"
        assert references["doc:d3"].list_id == "901524674601"
        assert references["doc:d3"].title == "ClickUp Doc"
        assert all(
            item.provider == "clickup_doc" and item.found_in == "workspace"
            for item in references.values()
        )
        assert report.docs_listed == 3 and report.references_added == 3
        assert seen["kwargs"]["listed"] is True

    def test_a_doc_in_a_list_the_poll_does_not_read_is_left_out(self, monkeypatch):
        seen = {}

        def record(references, **kwargs):
            seen["references"] = references
            return ReferenceDiff(), []

        monkeypatch.setattr(sync.reference_store, "sync_workspace_docs", record)
        monkeypatch.setattr(sync.config, "ALLOWED_LIST_IDS", frozenset())
        monkeypatch.setattr(sync.config, "BLOCKED_LIST_IDS", frozenset({"blocked"}))

        class Client:
            def list_docs(self):
                return [
                    {"id": "in-blocked", "parent": {"id": "blocked", "type": 6}},
                    {"id": "in-list", "parent": {"id": "open", "type": 6}},
                    {"id": "in-folder", "parent": {"id": "blocked", "type": 5}},
                ]

        sync.sync_workspace_docs(Client(), sync.SyncReport())

        assert [item.reference_id for item in seen["references"]] == ["doc:in-list", "doc:in-folder"]

    def sweep_with_misses(self, monkeypatch, misses, *, listed_docs=40):
        """One sweep over `listed_docs` live Docs plus `misses`; returns (deleted, report)."""
        deleted = []
        monkeypatch.setattr(
            sync.reference_store, "sync_workspace_docs",
            lambda references, **_: (ReferenceDiff(kept=len(references)), misses),
        )
        monkeypatch.setattr(
            sync.reference_store, "delete_workspace_docs",
            lambda ids: deleted.extend(ids) or list(ids),
        )

        class Client:
            def list_docs(self):
                return [{"id": f"d{n}", "parent": {"id": "f1", "type": 5}} for n in range(listed_docs)]

        report = sync.SyncReport()
        sync.sync_workspace_docs(Client(), report)
        return deleted, report

    def test_a_doc_gone_three_times_over_72_hours_is_deleted_and_no_sooner(self, monkeypatch):
        monkeypatch.setattr(sync.config, "CLEANUP_ENABLED", True)
        now = datetime.now(timezone.utc)
        deleted, report = self.sweep_with_misses(monkeypatch, [
            DocMiss("doc:gone", 3, now - timedelta(hours=73)),
            DocMiss("doc:one-afternoon", 9, now - timedelta(hours=2)),
            DocMiss("doc:twice", 2, now - timedelta(hours=500)),
        ])
        assert deleted == ["doc:gone"], "both conditions, never either (FR-25)"
        assert report.docs_missing == 3 and report.references_removed == 1

    def test_past_the_ceiling_nothing_is_deleted(self, monkeypatch):
        monkeypatch.setattr(sync.config, "CLEANUP_ENABLED", True)
        long_ago = datetime.now(timezone.utc) - timedelta(hours=100)
        deleted, report = self.sweep_with_misses(
            monkeypatch, [DocMiss(f"doc:m{n}", 3, long_ago) for n in range(3)], listed_docs=1,
        )
        assert deleted == [] and "ceiling" in report.errors[0]

    def test_with_removal_switched_off_a_confirmed_doc_stays(self, monkeypatch):
        monkeypatch.setattr(sync.config, "CLEANUP_ENABLED", False)
        long_ago = datetime.now(timezone.utc) - timedelta(hours=100)
        deleted, _ = self.sweep_with_misses(monkeypatch, [DocMiss("doc:gone", 3, long_ago)])
        assert deleted == []

    def test_a_listing_that_fails_marks_nothing(self, monkeypatch):
        called = []
        monkeypatch.setattr(sync.reference_store, "sync_workspace_docs", called.append)

        class Client:
            def list_docs(self):
                raise httpx.ConnectError("ClickUp is down")

        sync.sync_workspace_docs(Client(), sync.SyncReport())

        assert called == [], "an outage says nothing about which Docs exist (FR-25)"

    @pytest.mark.parametrize("switch", ["DOCS_ENABLED", "ENABLED"])
    def test_switched_off_it_asks_nothing(self, monkeypatch, switch):
        owner = sync.config if switch == "DOCS_ENABLED" else sync.attachments_config
        monkeypatch.setattr(owner, switch, False)
        stored, asked = [], []
        monkeypatch.setattr(sync.reference_store, "sync_workspace_docs", stored.append)

        class Client:
            def list_docs(self):
                asked.append(1)
                return []

        sync.sync_workspace_docs(Client(), sync.SyncReport())

        assert asked == [] and stored == []


class Store:
    def __init__(self, rows):
        self.rows = rows

    def known_task(self, task_id):
        row = next((row for row in self.rows if row.task_id == task_id), None)
        return TaskFacts(task_id=row.task_id, task_url=row.task_url) if row else None

    def references_for_task(self, task_id):
        return [row for row in self.rows if row.task_id == task_id and row.removed_at is None]

    def find_reference(self, token):
        url = links.normalize_url(token) if token.startswith("http") else token
        return [row for row in self.rows if row.url == url or row.reference_id == token]

    def all_references(self):
        return [row for row in self.rows if row.removed_at is None]


class TestAskingAboutADoc:
    def test_a_doc_no_task_links_opens_by_any_link_to_it(self):
        resolved = resolve(
            f"https://app.clickup.com/{WS}/v/dc/2kyr8cca-1795/2kyr8cca-1295 what is the exit criterion",
            store=Store([doc_reference()]),
        )
        assert [item.reference_id for item in resolved.references] == ["doc:2kyr8cca-1795"]

    def test_a_deleted_doc_is_refused_with_when(self):
        gone = doc_reference(removed_at=datetime(2026, 9, 13, tzinfo=timezone.utc))
        with pytest.raises(AttachmentRequestError, match="removed from ClickUp on 2026-09-13"):
            resolve(f"{DOC_URL} what changed", store=Store([gone]))

    def test_a_doc_the_named_task_does_not_link_is_refused_as_such(self):
        """Not "is on task ''": a workspace row is on no task."""
        sheet = Reference(
            reference_id="link:sheet", task_id="86cax8vty",
            task_url="https://app.clickup.com/t/86cax8vty", task_name="VLT-101",
            list_id="", list_name="", kind="link", provider="google_sheets",
            title="Tracker", url="https://docs.google.com/spreadsheets/d/abc",
            found_in="description",
        )
        with pytest.raises(AttachmentRequestError, match="is not on task"):
            resolve(f"86cax8vty {DOC_URL} what changed", store=Store([sheet, doc_reference()]))
