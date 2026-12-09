"""Failure notification coverage; all webhook traffic is intercepted."""

import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from slack_app import alerts, main
from slack_app.config import Settings, load_settings
from slack_app.vault_client import Answer, VaultError


@pytest.fixture
def settings():
    return Settings("xoxb-test", "xapp-test", "/vault", "http://vault.test", 180, 2, "INFO",
                    alert_webhook="https://hooks.test/secret-webhook")


@pytest.fixture
def webhook(monkeypatch):
    state = {"requests": [], "status": 200, "error": None}

    @asynccontextmanager
    async def post(url, **kwargs):
        state["requests"].append((url, kwargs))
        if state["error"]:
            raise state["error"]
        yield SimpleNamespace(status=state["status"])

    @asynccontextmanager
    async def session(**kwargs):
        assert kwargs["timeout"].total == 5
        yield SimpleNamespace(post=post)

    monkeypatch.setattr(alerts.aiohttp, "ClientSession", session)
    return state


@pytest.mark.parametrize("error,kind", [
    (httpx.ReadTimeout("private-question"), "api_timeout"),
    (httpx.ConnectTimeout("private-question"), "api_timeout"),
    (httpx.ConnectError("private-question"), "api_connection"),
    (VaultError("private-question"), "api_response"),
    (RuntimeError("private-question"), "unexpected_error"),
])
def test_question_failure_alerts_with_safe_diagnostics(monkeypatch, settings, webhook, caplog, error, kind):
    monkeypatch.setattr(main, "ask", AsyncMock(side_effect=error))
    with caplog.at_level(logging.ERROR, logger="vault.slack"):
        reply = asyncio.run(main.answer_question("private-question", "U1", settings))
    assert reply["response_type"] == "ephemeral"
    assert len(webhook["requests"]) == 1
    url, request = webhook["requests"][0]
    assert url == settings.alert_webhook
    assert request["allow_redirects"] is False
    text = request["json"]["text"]
    assert f"kind={kind}" in caplog.text
    assert f"error={type(error).__name__}" in caplog.text
    assert "elapsed_seconds=" in caplog.text
    assert "read_timeout_seconds=180" in caplog.text
    for technical in ("kind=", "error=", "elapsed_seconds=", "read_timeout_seconds=", "journalctl", "U1"):
        assert technical not in text
        assert technical not in reply["text"]
    for secret in ("private-question", settings.alert_webhook, settings.slack_bot_token, settings.slack_app_token):
        assert secret not in text
        assert secret not in caplog.text
        assert secret not in reply["text"]


@pytest.mark.parametrize("failure", [503, RuntimeError("https://hooks.test/secret-webhook"), TimeoutError()])
def test_webhook_failure_preserves_user_reply(monkeypatch, settings, webhook, caplog, failure):
    if isinstance(failure, int):
        webhook["status"] = failure
    else:
        webhook["error"] = failure
    monkeypatch.setattr(main, "ask", AsyncMock(side_effect=httpx.ReadTimeout("slow")))
    reply = asyncio.run(main.answer_question("q", "U1", settings))
    assert "too long" in reply["text"]
    assert "incident alert delivery failed" in caplog.text
    assert settings.alert_webhook not in caplog.text


def test_success_does_not_send_alert(monkeypatch, settings, webhook):
    monkeypatch.setattr(main, "ask", AsyncMock(return_value=Answer("answer", [])))
    reply = asyncio.run(main.answer_question("q", "U1", settings))
    assert reply["response_type"] == "in_channel"
    assert not webhook["requests"]


def test_stalled_webhook_has_an_overall_deadline(monkeypatch, settings, caplog):
    real_timeout = asyncio.timeout

    def short_timeout(seconds):
        assert seconds == 5
        return real_timeout(0.01)

    @asynccontextmanager
    async def stalled_session(**kwargs):
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(alerts.asyncio, "timeout", short_timeout)
    monkeypatch.setattr(alerts.aiohttp, "ClientSession", stalled_session)
    monkeypatch.setattr(main, "ask", AsyncMock(side_effect=httpx.ReadTimeout("slow")))
    reply = asyncio.run(main.answer_question("q", "U1", settings))
    assert "too long" in reply["text"]
    assert "alert delivery failed error=TimeoutError" in caplog.text


def test_empty_webhook_logs_only(monkeypatch, webhook, caplog):
    settings = Settings("xoxb-test", "xapp-test", "/vault", "http://vault.test", 180, 2, "INFO")
    monkeypatch.setattr(main, "ask", AsyncMock(side_effect=httpx.ReadTimeout("slow")))
    asyncio.run(main.answer_question("q", "U1", settings))
    assert "kind=api_timeout" in caplog.text
    assert not webhook["requests"]


@pytest.mark.parametrize("failure", [SimpleNamespace(status_code=500), RuntimeError("private-response-url")])
def test_slack_reply_delivery_failure_alerts(settings, webhook, caplog, failure):
    respond = AsyncMock(side_effect=failure) if isinstance(failure, Exception) else AsyncMock(return_value=failure)
    asyncio.run(main.deliver_response(respond, {"text": "answer"}, "U1", settings))
    assert len(webhook["requests"]) == 1
    text = webhook["requests"][0][1]["json"]["text"]
    assert "kind=slack_delivery" in caplog.text
    assert "kind=" not in text
    assert "private-response-url" not in text


def test_shutdown_cancellation_propagates(monkeypatch, settings, webhook):
    monkeypatch.setattr(main, "ask", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.answer_question("q", "U1", settings))
    assert not webhook["requests"]


def test_load_settings_reads_webhook(monkeypatch, settings, tmp_path):
    token = tmp_path / "service.token"
    token.write_text("t" * 43)
    monkeypatch.setenv("VAULT_SERVICE_TOKEN_FILE", str(token))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test")
    monkeypatch.setenv("VAULT_ALERT_WEBHOOK", settings.alert_webhook)
    loaded = load_settings()
    assert loaded.alert_webhook == settings.alert_webhook
    assert loaded.alert_webhook not in repr(loaded)
