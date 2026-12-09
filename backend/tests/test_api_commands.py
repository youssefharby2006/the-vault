"""`/clickup` and `/comments` at the endpoint: what is refused before the graph runs."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import api
from auth import config as auth_config


class StubGraph:
    def __init__(self):
        self.seen_states = []

    async def astream(self, state, **_kwargs):
        self.seen_states.append(dict(state))
        yield {"type": "custom", "data": {"event": "token", "data": {"text": "ok"}}}


def events(response) -> list[tuple[str, dict]]:
    out, name = [], None
    for line in response.text.splitlines():
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and name:
            out.append((name, json.loads(line.split(":", 1)[1])))
            name = None
    return out


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(auth_config, "ENFORCE", False)
    stub = StubGraph()
    monkeypatch.setattr(api, "compiled_graph", stub)
    return stub


@pytest.mark.parametrize("command", ["/clickup", "/comments"])
def test_a_custom_task_id_is_refused_rather_than_narrowed_to_nothing(graph, command):
    """Everything is stored under ClickUp's own id, so a custom one answered
    every question with "not in this task"."""
    response = TestClient(api.app).post(
        "/api/ask", json={"question": f"{command} task:PROJ-12 what changed"}
    )
    [(name, payload)] = events(response)
    assert name == "error" and payload["code"] == "invalid_request"
    assert "custom task id" in payload["message"]
    assert graph.seen_states == []


@pytest.mark.parametrize("question", [None, ["a list"], 42])
def test_a_question_that_is_not_text_is_refused_not_a_crash(graph, question):
    response = TestClient(api.app).post("/api/ask", json={"question": question})
    assert response.status_code == 200
    [(name, payload)] = events(response)
    assert name == "error" and payload["code"] == "invalid_request"
