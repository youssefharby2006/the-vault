"""The gateway client, against a fake transport (2026-09-15).

Every payload shape here was measured against the live mirror, because the
gateway is not ClickUp's API wearing a different hostname:

  * the list response is flat, with no `raw` and no list or folder names;
  * `limit` above 500 returns an EMPTY page, not a clamped one;
  * comments rename ClickUp's fields and attach replies inline, nested;
  * attachments and Docs are not served at all.

No network: httpx is driven by a MockTransport.
"""

from __future__ import annotations

import httpx
import pytest

from clickup import config
from clickup.client import AttachmentGone, ClickUpError
from clickup.gateway import PAGE_MAX, GatewayClient

SPACES = {"items": [{"id": "sp1", "name": "End-Clients"}]}
FOLDERS = {"items": [{"id": "fo1", "name": "VF", "space_id": "sp1"}]}
LISTS = {"items": [{"id": "li1", "name": "Work Orders", "space_id": "sp1", "folder_id": "fo1"}]}


def listing_task(task_id="abc123", status="Closed", stype="closed", updated=2000, **over):
    task = {
        "id": task_id,
        "name": f"Task {task_id}",
        "url": f"https://app.clickup.com/t/{task_id}",
        "status": status,
        "status_type": stype,
        "list_id": "li1",
        "folder_id": "fo1",
        "space_id": "sp1",
        "date_updated": updated,
        "description": "A description.",
        "parent": None,
    }
    task.update(over)
    return task


def detail(task_id="abc123", fields=None):
    return {
        "id": task_id,
        "list_id": "li1",
        "folder_id": "fo1",
        "space_id": "sp1",
        "custom_fields": fields or [],
        "raw": {
            "id": task_id,
            "name": f"Task {task_id}",
            "url": f"https://app.clickup.com/t/{task_id}",
            "status": {"status": "Closed", "type": "closed"},
            "list": {"id": "li1"},
            "folder": {"id": "fo1"},
            "space": {"id": "sp1"},
            "date_updated": "2000",
            "text_content": "A description.",
            "archived": False,
            "custom_fields": fields or [],
        },
    }


def client_for(handler, *, overlap_ms=0) -> GatewayClient:
    """No overlap by default, so the cursor tests read the cursor exactly."""
    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gw.invalid")
    return GatewayClient(key="vault_test", client=http, overlap_ms=overlap_ms)


def routed(tasks, *, comments=None, fields=None, total=None):
    """A handler serving the standard endpoints from a task list."""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/spaces":
            return httpx.Response(200, json=SPACES)
        if path == "/api/folders":
            return httpx.Response(200, json=FOLDERS)
        if path == "/api/lists":
            return httpx.Response(200, json=LISTS)
        if path == "/api/tasks":
            limit = int(request.url.params.get("limit", 0))
            offset = int(request.url.params.get("offset", 0))
            # The live trap as first measured: an empty page rather than a
            # clamp or an error. The mirror answers 422 today, which would be
            # loud; this keeps the silent case covered, because the clamp is
            # what has to hold either way.
            if limit > PAGE_MAX:
                return httpx.Response(200, json={"items": [], "total": len(tasks)})
            page = tasks[offset : offset + limit]
            return httpx.Response(200, json={"items": page, "total": total or len(tasks)})
        if path.endswith("/comments"):
            return httpx.Response(200, json={"items": comments or []})
        if path.startswith("/api/tasks/"):
            return httpx.Response(200, json=detail(path.rsplit("/", 1)[-1], fields))
        return httpx.Response(404, json={"detail": "Not found."})
    return handler


class TestFinishedTasks:
    def test_it_returns_finished_tasks_oldest_first(self):
        tasks = [
            listing_task("b", updated=3000),
            listing_task("a", updated=1000),
            listing_task("c", updated=2000),
        ]
        with client_for(routed(tasks)) as c:
            got = c.finished_tasks_since(0)
        assert [t.id for t in got] == ["a", "c", "b"]

    def test_unfinished_tasks_are_left_out(self):
        tasks = [listing_task("a"), listing_task("b", status="in progress", stype="custom")]
        with client_for(routed(tasks)) as c:
            assert [t.id for t in c.finished_tasks_since(0)] == ["a"]

    def test_the_cursor_filters_by_update_time(self):
        tasks = [listing_task("old", updated=1000), listing_task("new", updated=5000)]
        with client_for(routed(tasks)) as c:
            assert [t.id for t in c.finished_tasks_since(2000)] == ["new"]

    def test_keep_admits_a_reopened_task(self):
        """The index still holds its documents, so the sweep must see it."""
        tasks = [listing_task("reopened", status="in progress", stype="custom")]
        with client_for(routed(tasks)) as c:
            assert c.finished_tasks_since(0) == []
            kept = c.finished_tasks_since(0, keep=lambda t: t.id == "reopened")
        assert [t.id for t in kept] == ["reopened"]

    def test_names_are_resolved_from_the_lookup(self):
        """The listing carries ids only; the folder name is the client key."""
        with client_for(routed([listing_task()])) as c:
            task = c.finished_tasks_since(0)[0]
        assert task.list_name == "Work Orders"
        assert task.folder_name == "VF"
        assert task.space_id == "sp1"

    def test_it_pages_and_never_asks_above_the_cap(self):
        tasks = [listing_task(f"t{n}", updated=1000 + n) for n in range(PAGE_MAX + 25)]
        asked: list[int] = []

        base = routed(tasks)
        def handler(request):
            if request.url.path == "/api/tasks":
                asked.append(int(request.url.params.get("limit", 0)))
            return base(request)

        with client_for(handler) as c:
            got = c.finished_tasks_since(0)

        assert len(got) == PAGE_MAX + 25, "a page above the cap returns nothing, so it must not be asked"
        assert asked and max(asked) <= PAGE_MAX

    def test_a_limit_caps_what_comes_back(self):
        tasks = [listing_task(f"t{n}", updated=1000 + n) for n in range(10)]
        with client_for(routed(tasks)) as c:
            assert len(c.finished_tasks_since(0, limit=3)) == 3


class TestTaskDetail:
    def test_get_task_parses_raw_and_fills_the_names(self):
        with client_for(routed([listing_task()])) as c:
            task = c.get_task("abc123")
        assert task.id == "abc123"
        assert task.list_name == "Work Orders" and task.folder_name == "VF"

    def test_custom_fields_come_back(self):
        fields = [{"name": "Skill Tier", "type": "short_text", "value": "2"}]
        with client_for(routed([listing_task()], fields=fields)) as c:
            assert len(c.custom_fields("abc123")) == 1

    def test_filling_in_the_names_does_not_drop_the_custom_fields(self):
        """The regression: the listing has the names the raw object lacks, so
        `get_task` rebuilds the task to fill them in. That rebuild used to omit
        `custom_fields`, and every header line went with it, silently and only
        for the tasks whose names needed reconciling."""
        fields = [{"name": "Skill Tier", "type": "short_text", "value": "2"}]
        with client_for(routed([listing_task()], fields=fields)) as c:
            task = c.get_task("abc123")
        assert task.list_name == "Work Orders", "the rebuild must still have happened"
        assert [f["name"] for f in task.custom_fields] == ["Skill Tier"]

    def test_a_detail_without_raw_is_refused(self):
        def handler(request):
            if request.url.path.startswith("/api/tasks/"):
                return httpx.Response(200, json={"id": "abc123"})
            return routed([])(request)
        with client_for(handler) as c, pytest.raises(ClickUpError):
            c.get_task("abc123")


class TestComments:
    def test_gateway_field_names_are_translated(self):
        comments = [{
            "id": "c1", "text": "The migration is done.", "date": 1000,
            "user_name": "Sara Nasr", "is_bot": False, "replies": [],
        }]
        with client_for(routed([listing_task()], comments=comments)) as c:
            got = c.comments_for("abc123")
        assert len(got) == 1
        assert got[0].text == "The migration is done."
        assert got[0].author == "Sara Nasr"

    def test_nested_replies_are_flattened_and_linked(self):
        comments = [{
            "id": "c1", "text": "parent", "date": 1000, "user_name": "A",
            "is_bot": False,
            "replies": [{
                "id": "c2", "text": "reply", "date": 2000, "user_name": "B",
                "is_bot": False,
                "replies": [{"id": "c3", "text": "deeper", "date": 3000,
                             "user_name": "C", "is_bot": False, "replies": []}],
            }],
        }]
        with client_for(routed([listing_task()], comments=comments)) as c:
            got = {x.id: x for x in c.comments_for("abc123")}
        assert set(got) == {"c1", "c2", "c3"}, "a third of the conversation lives in replies"
        assert got["c2"].parent_comment_id == "c1" and got["c2"].is_reply
        assert got["c3"].parent_comment_id == "c2"

    def test_bot_comments_are_dropped(self):
        comments = [
            {"id": "b1", "text": "NEW WORK ORDER SUBMITTED", "date": 1,
             "user_name": "ClickBot", "is_bot": True, "replies": []},
            {"id": "c1", "text": "real", "date": 2, "user_name": "A",
             "is_bot": False, "replies": []},
        ]
        with client_for(routed([listing_task()], comments=comments)) as c:
            assert [x.id for x in c.comments_for("abc123")] == ["c1"]


class TestWhatTheMirrorLacks:
    def test_attachments_raise_gone_rather_than_retrying_forever(self):
        with client_for(routed([])) as c, pytest.raises(AttachmentGone):
            c.download_attachment("abc123", "att1")

    def test_docs_are_empty(self):
        with client_for(routed([])) as c:
            assert c.list_docs() == []


class TestFailures:
    @pytest.mark.parametrize("status", [401, 403])
    def test_a_refused_key_says_what_to_check(self, status):
        def handler(request):
            return httpx.Response(status, json={"detail": "nope"})
        with client_for(handler) as c, pytest.raises(ClickUpError) as err:
            c.finished_tasks_since(0)
        assert "tailnet" in str(err.value) or "VAULT_GATEWAY_KEY" in str(err.value)

    def test_a_server_error_is_reported_not_swallowed(self):
        def handler(request):
            return httpx.Response(503, text="down")
        with client_for(handler) as c, pytest.raises(ClickUpError):
            c.health()


class TestTheSourceSwitch:
    def test_the_source_is_one_of_the_two_known_values(self, monkeypatch):
        """Was `test_the_default_source_is_clickup`, asserting `SOURCE in
        {"clickup", "gateway"}`, which is true of either value and so could
        never fail. It passed while the deployment was pointed at ClickUp's API
        with a gateway key, 401-ing on every poll. The real protection is
        `require_credentials` below; this only pins the vocabulary."""
        monkeypatch.delenv("CLICKUP_SOURCE", raising=False)
        assert config.SOURCE in {"clickup", "gateway"}


class TestCredentialsAreCheckedPerSource:
    """The misconfiguration that wrote nothing: a `vault_...` key reaches the
    gateway and is refused by api.clickup.com, so which source is selected is
    part of whether the credentials are valid at all."""

    def test_a_gateway_key_on_the_clickup_path_is_refused_at_startup(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "clickup")
        monkeypatch.setattr(config, "TOKEN", "vault_abc123")
        monkeypatch.setattr(config, "TEAM_ID", "36010450")
        with pytest.raises(RuntimeError) as err:
            config.require_credentials()
        assert "CLICKUP_SOURCE=gateway" in str(err.value), "the error must say the fix"

    def test_a_real_clickup_token_still_passes(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "clickup")
        monkeypatch.setattr(config, "TOKEN", "pk_12345_ABCDEF")
        monkeypatch.setattr(config, "TEAM_ID", "36010450")
        config.require_credentials()

    def test_the_clickup_path_still_demands_both_variables(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "clickup")
        monkeypatch.setattr(config, "TOKEN", "pk_12345_ABCDEF")
        monkeypatch.setattr(config, "TEAM_ID", "")
        with pytest.raises(RuntimeError, match="CLICKUP_TEAM_ID"):
            config.require_credentials()

    def test_the_gateway_path_needs_no_team_id(self, monkeypatch):
        """The mirror serves one workspace and takes no team parameter."""
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setattr(config, "TOKEN", "vault_abc123")
        monkeypatch.setattr(config, "TEAM_ID", "")
        config.require_credentials()

    def test_the_gateway_path_accepts_the_guide_variable(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setattr(config, "TOKEN", "")
        monkeypatch.setenv("VAULT_GATEWAY_KEY", "vault_abc123")
        config.require_credentials()

    def test_the_gateway_path_with_no_key_at_all_is_refused(self, monkeypatch):
        monkeypatch.setattr(config, "SOURCE", "gateway")
        monkeypatch.setattr(config, "TOKEN", "")
        monkeypatch.delenv("VAULT_GATEWAY_KEY", raising=False)
        with pytest.raises(RuntimeError, match="VAULT_GATEWAY_KEY"):
            config.require_credentials()
