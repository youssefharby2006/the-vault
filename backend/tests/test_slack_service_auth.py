"""The service token can ask a question but cannot become a browser session."""
import asyncio
import hashlib
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

import api
from auth import service_token
from slack_app import vault_client


@pytest.fixture
def credential(tmp_path, monkeypatch):
    token_file, digest_file = tmp_path / "token", tmp_path / "digest"
    service_token.issue(token_file, digest_file)
    monkeypatch.setenv("VAULT_SLACK_TOKEN_HASH_FILE", str(digest_file))
    monkeypatch.setattr(api.auth_config, "ENFORCE", True)
    return token_file, digest_file


def headers(credential):
    return {"Authorization": "Bearer " + credential[0].read_text().strip()}


def test_invalid_service_credentials_never_run_a_question(credential, monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(api, "_answer", answer)
    client = TestClient(api.app)
    for authorization in ({}, {"Authorization": "Bearer " + "x" * 43}):
        response = client.post("/api/integrations/slack/ask", headers=authorization,
                               json={"question": "hello"})
        assert response.status_code == 401
    answer.assert_not_called()


def test_service_identity_is_separate_from_browser_accounts(credential, monkeypatch):
    from fastapi.responses import JSONResponse
    answer = AsyncMock(return_value=JSONResponse({"answer": "done", "sources": []}))
    monkeypatch.setattr(api, "_answer", answer)
    client = TestClient(api.app)
    response = client.post("/api/integrations/slack/ask", headers=headers(credential),
                           json={"question": "hello"})
    assert response.status_code == 200
    # No browser caller, a named service, and a body built here rather than
    # the request's own parsed one.
    assert answer.await_args.kwargs == {"caller": None, "service": "slack"}
    # `response_profile` is set by the route, not taken from the request: this
    # is the only door into Slack, and without it the Slack presentation rules
    # in generation/prompt_builder.py were unreachable.
    assert answer.await_args.args[1] == {
        "question": "hello", "stream": False, "response_profile": "slack",
    }
    assert answer.await_args.args[0].state.service_identity == "slack"
    assert client.post("/api/ask", headers=headers(credential),
                       json={"question": "hello"}).status_code == 401
    assert client.get("/api/conversations", headers=headers(credential)).status_code == 401


def test_service_cannot_select_a_browser_conversation_or_stream(credential, monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(api, "_answer", answer)
    client = TestClient(api.app)
    for extra in ({"conversation_id": "someone-elses"}, {"stream": True}, {"document": {}}):
        response = client.post("/api/integrations/slack/ask", headers=headers(credential),
                               json={"question": "hello", **extra})
        assert response.status_code == 400
    answer.assert_not_called()


def test_service_is_refused_the_client_work_commands(credential, monkeypatch):
    """ADR-004: nothing from ClickUp leaves the machine, and Slack is off it.

    Refused before the graph, so a sentinel that would fail if touched stands
    in for it. The browser path for the same commands is covered in
    test_ask_response_modes, which has a graph to answer them with.
    """
    monkeypatch.setattr(api, "compiled_graph", object())
    client = TestClient(api.app)
    for question in ("/clickup what is open?", "/comments 868j1zcc7 why?",
                     "/work anything", "/attachment the sheet", "/ATTACHMENTS x"):
        response = client.post("/api/integrations/slack/ask", headers=headers(credential),
                               json={"question": question})
        assert response.status_code == 400, question
        body = response.json()["error"]
        assert body["code"] == "invalid_request"
        assert body["message"] == api.SERVICE_COMMANDS_REFUSED


def test_rotation_and_revocation_take_effect_without_api_restart(credential, monkeypatch):
    monkeypatch.setattr(api, "health", lambda: {
        "status": "ok", "generation": True, "retriever_loaded": True, "graph_ready": True,
    })
    client = TestClient(api.app)
    old = headers(credential)
    assert client.get("/api/integrations/slack/status", headers=old).status_code == 200
    service_token.issue(*credential)
    assert client.get("/api/integrations/slack/status", headers=old).status_code == 401
    assert client.get("/api/integrations/slack/status", headers=headers(credential)).status_code == 200
    credential[1].unlink()
    assert client.get("/api/integrations/slack/status", headers=headers(credential)).status_code == 401


def test_digest_does_not_store_raw_token(credential):
    raw = credential[0].read_text().strip()
    stored = credential[1].read_text().strip()
    assert stored == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in stored


def test_slack_client_sends_credential_and_requests_json(monkeypatch):
    real_client = httpx.AsyncClient
    def handle(request):
        assert request.url.path == "/api/integrations/slack/ask"
        assert request.headers["authorization"] == "Bearer test-service-token"
        assert b'"stream":false' in request.content
        return httpx.Response(200, json={"answer": "Complete answer", "sources": []})
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", lambda **kw:
                        real_client(transport=httpx.MockTransport(handle), **kw))
    answer = asyncio.run(vault_client.ask("hello", "http://vault.test", 5,
                                         service_token="test-service-token"))
    assert answer.text == "Complete answer"
