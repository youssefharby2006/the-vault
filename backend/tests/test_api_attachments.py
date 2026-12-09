"""`/attachment` at the endpoint: refused with a reason, or handed to the graph."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import api
from attachments import config as attachments_config
from attachments.model import Reference
from attachments.request import AttachmentRequestError, Resolved
from auth import config as auth_config


class StubGraph:
    def __init__(self):
        self.seen_states = []

    async def astream(self, state, **_kwargs):
        self.seen_states.append(dict(state))
        yield {"type": "custom", "data": {"event": "sources", "data": {"sources": []}}}
        yield {"type": "custom", "data": {"event": "token", "data": {"text": "ok"}}}
        yield {"type": "updates", "data": {"answer_from_attachments": {"final_answer": "ok"}}}


def events(response) -> list[tuple[str, dict]]:
    out = []
    name = None
    for line in response.text.splitlines():
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and name:
            out.append((name, json.loads(line.split(":", 1)[1])))
            name = None
    return out


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(auth_config, "ENFORCE", False)
    monkeypatch.setattr(api, "compiled_graph", StubGraph())
    return TestClient(api.app)


def ask(client, question):
    return client.post("/api/ask", json={"question": question})


class TestSwitchedOff:
    def test_the_command_says_so_when_the_route_is_missing(self, client, monkeypatch):
        monkeypatch.setattr(api, "attachment_route", None)
        response = ask(client, "/attachment 868j1zcc7 what is the total")
        [(name, payload)] = events(response)
        assert name == "error" and payload["code"] == "attachments_disabled"

    def test_health_distinguishes_off_from_broken(self, client, monkeypatch):
        monkeypatch.setattr(api, "attachment_route", None)
        monkeypatch.setattr(attachments_config, "ENABLED", True)
        assert client.get("/api/health").json()["attachment_reader"] == "enabled-but-unavailable"
        monkeypatch.setattr(attachments_config, "ENABLED", False)
        assert client.get("/api/health").json()["attachment_reader"] == "disabled"


class TestResolution:
    @pytest.fixture(autouse=True)
    def route(self, monkeypatch):
        monkeypatch.setattr(api, "attachment_route", object())
        monkeypatch.setattr(api, "attachment_client", None)

    def test_a_refusal_reaches_the_person_verbatim(self, client, monkeypatch):
        def refuse(question, *, store, refresh):
            raise AttachmentRequestError("Ask something about the attachment, for example: x")

        monkeypatch.setattr(api, "resolve_attachments", refuse)
        [(name, payload)] = events(ask(client, "/attachment 868j1zcc7"))
        assert name == "error" and payload["code"] == "invalid_request"
        assert payload["message"].startswith("Ask something about the attachment")

    def test_a_lookup_outage_is_not_a_bad_request(self, client, monkeypatch):
        def boom(question, *, store, refresh):
            raise RuntimeError("db down")

        monkeypatch.setattr(api, "resolve_attachments", boom)
        [(name, payload)] = events(ask(client, "/attachment 868j1zcc7 what"))
        assert name == "error" and payload["code"] == "attachments_unavailable"

    def test_the_graph_gets_the_query_and_the_references(self, client, monkeypatch):
        reference = Reference(
            reference_id="r1", task_id="868j1zcc7", task_url="https://app.clickup.com/t/868j1zcc7",
            task_name="Reports", list_id="l", list_name="L", kind="link", provider="google_sheets",
            title="Budget", url="https://docs.google.com/spreadsheets/d/abc", found_in="description",
        )
        seen = {}

        def resolve(question, *, store, refresh):
            seen["question"] = question
            seen["refresh"] = refresh
            return Resolved(queries=["what is the total", "and the date"], references=[reference])

        monkeypatch.setattr(api, "resolve_attachments", resolve)
        response = ask(client, "/attachment 868j1zcc7 what is the total")
        assert [name for name, _ in events(response)][-1] == "done"

        assert seen["question"] == "868j1zcc7 what is the total"
        assert seen["refresh"] is None, "no ClickUp client, so no live verification"
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "attachments" and state["question"] == "what is the total / and the date"
        assert state["queries"] == ["what is the total", "and the date"]
        assert state["attachments"][0]["reference_id"] == "r1"
        assert state["attachments"][0]["url"] == "https://docs.google.com/spreadsheets/d/abc"

    def test_a_plain_question_is_untouched(self, client, monkeypatch):
        monkeypatch.setattr(api, "resolve_attachments", lambda *a, **k: pytest.fail("must not resolve"))
        ask(client, "how do I build a workflow")
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "documents" and "attachments" not in state


class TestClickupCommand:
    def test_a_task_narrows_the_question(self, client):
        ask(client, "/clickup https://app.clickup.com/t/90152645002/123nktjqevx what was built")
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "clickup" and state["task_id"] == "123nktjqevx"
        assert state["question"] == "what was built"
        assert state["queries"] == ["what was built"]

    def test_without_a_task_the_whole_corpus_is_read(self, client):
        ask(client, "/clickup what was built for growship")
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "clickup" and "task_id" not in state
        assert state["queries"] == ["what was built for growship"]

    def test_a_list_of_questions_is_one_answer_each(self, client):
        ask(client, '/clickup 868j1zcc7 ["what was built", "what was delivered"]')
        [state] = api.compiled_graph.seen_states
        assert state["task_id"] == "868j1zcc7"
        assert state["queries"] == ["what was built", "what was delivered"]
        assert state["question"] == "what was built / what was delivered"

    def test_a_task_with_no_question_is_refused_with_the_right_hint(self, client):
        [(name, payload)] = events(ask(client, "/clickup 868j1zcc7"))
        assert name == "error" and "/clickup" in payload["message"]

    def test_an_attachment_link_is_sent_to_the_attachment_command(self, client):
        [(name, payload)] = events(
            ask(client, "/clickup https://docs.google.com/spreadsheets/d/abc what is in it")
        )
        assert name == "error" and "/attachment" in payload["message"]
        assert api.compiled_graph.seen_states == []


class TestCommentsCommand:
    def test_the_same_shape_as_the_other_commands(self, client):
        ask(client, '/comments 868j1zcc7 ["what did the client say", "who signed off"]')
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "comments" and state["task_id"] == "868j1zcc7"
        assert state["queries"] == ["what did the client say", "who signed off"]

    def test_without_a_task_every_comment_is_read(self, client):
        ask(client, "/comments what did the client say about the deadline")
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "comments" and "task_id" not in state
        assert state["queries"] == ["what did the client say about the deadline"]

    def test_the_old_name_still_works(self, client):
        ask(client, "/work what did the client say")
        [state] = api.compiled_graph.seen_states
        assert state["source"] == "comments"

    def test_a_bare_command_is_refused_with_an_example(self, client):
        [(name, payload)] = events(ask(client, "/comments"))
        assert name == "error" and "/comments" in payload["message"]
