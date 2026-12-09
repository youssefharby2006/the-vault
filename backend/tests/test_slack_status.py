"""Readiness checks must stay quick, private, and independent of generation."""

import asyncio
import functools
from unittest.mock import AsyncMock

import httpx
import pytest

from slack_app import main, vault_client
from slack_app.config import Settings


HEALTHY = {"status": "ok", "generation": True, "retriever_loaded": True, "graph_ready": True}
SETTINGS = Settings("xoxb-test", "xapp-test", "/vault", "http://vault.test", 1200, 2, "INFO")


@pytest.mark.parametrize("payload,expected", [
    (HEALTHY, True),
    ({**HEALTHY, "status": "degraded"}, False),
    ({**HEALTHY, "generation": False}, False),
    ({**HEALTHY, "retriever_loaded": False}, False),
    ({**HEALTHY, "graph_ready": False}, False),
    ({"status": "ok"}, False),
    ([], False),
    (None, False),
])
def test_health_checks_required_components_without_asking(monkeypatch, payload, expected):
    def handler(request):
        assert request.method == "GET"
        assert str(request.url) == "http://vault.test/api/integrations/slack/status"
        assert request.extensions["timeout"]["read"] == 5
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(vault_client.httpx, "AsyncClient", functools.partial(
        httpx.AsyncClient, transport=httpx.MockTransport(handler),
    ))
    assert asyncio.run(vault_client.is_ready(SETTINGS.vault_api_url)) is expected


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout("private details"),
    httpx.ConnectError("private details"),
    httpx.Response(503, json=HEALTHY),
    httpx.Response(200, text="private details"),
])
def test_unreachable_or_invalid_health_is_unavailable(monkeypatch, caplog, failure):
    def handler(request):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(vault_client.httpx, "AsyncClient", functools.partial(
        httpx.AsyncClient, transport=httpx.MockTransport(handler),
    ))
    assert asyncio.run(vault_client.is_ready(SETTINGS.vault_api_url)) is False
    assert "private details" not in caplog.text


def test_health_check_has_an_overall_deadline(monkeypatch):
    real_timeout = asyncio.timeout

    def short_timeout(seconds):
        assert seconds == 5
        return real_timeout(0.01)

    async def handler(request):
        await asyncio.Event().wait()

    monkeypatch.setattr(vault_client.asyncio, "timeout", short_timeout)
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", functools.partial(
        httpx.AsyncClient, transport=httpx.MockTransport(handler),
    ))
    assert asyncio.run(vault_client.is_ready(SETTINGS.vault_api_url)) is False


@pytest.mark.parametrize("ready", [True, False])
def test_status_acknowledges_first_and_replies_privately_without_generation(monkeypatch, ready):
    class FakeApp:
        def __init__(self, **kwargs):
            pass

        def command(self, name):
            assert name == "/vault"

            def register(handler):
                self.handler = handler
                return handler
            return register

    ack = AsyncMock()
    respond = AsyncMock(return_value=type("Response", (), {"status_code": 200})())

    async def check(api_url, *, service_token):
        ack.assert_awaited_once()
        assert api_url == SETTINGS.vault_api_url
        return ready

    monkeypatch.setattr(main, "AsyncApp", FakeApp)
    monkeypatch.setattr(main, "is_ready", check)
    ask = AsyncMock(side_effect=AssertionError("Status must not run RAG"))
    monkeypatch.setattr(main, "ask", ask)
    app = main.create_app(SETTINGS)
    asyncio.run(app.handler(ack, {"text": "  STATUS  ", "user_id": "U1"}, respond))
    ask.assert_not_awaited()
    respond.assert_awaited_once()
    reply = respond.await_args.kwargs
    assert reply["response_type"] == "ephemeral"
    assert ("ready to take questions" if ready else "temporarily unavailable") in reply["text"]
