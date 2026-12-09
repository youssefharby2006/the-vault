"""Slack app tests. No Slack, no API: the client is mocked at the transport."""

import asyncio
import functools
import json

import httpx
import pytest

from slack_app import main, vault_client
from slack_app.config import Settings, load_settings
from slack_app.render import (
    MAX_BLOCKS,
    build_message,
    sources_text,
    split_lines,
    split_paragraphs,
    to_mrkdwn,
)
from slack_app.vault_client import Answer, Source, VaultError, parse_answer

SETTINGS = Settings(
    slack_bot_token="xoxb-test",
    slack_app_token="xapp-test",
    slash_command="/vault",
    vault_api_url="http://vault.test",
    request_timeout_seconds=5.0,
    max_concurrent=1,
    log_level="INFO",
)


# ------------------------------------------------------------------ config


def test_load_settings_requires_both_tokens(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-1")
    monkeypatch.delenv("SLACK_APP_TOKEN", raising=False)
    with pytest.raises(ValueError):
        load_settings()


def test_load_settings_reads_defaults(monkeypatch, tmp_path):
    token = tmp_path / "service.token"
    token.write_text("t" * 43)
    monkeypatch.setenv("VAULT_SERVICE_TOKEN_FILE", str(token))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-1")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-1")
    monkeypatch.delenv("SLACK_SLASH_COMMAND", raising=False)
    monkeypatch.setenv("VAULT_API_URL", "http://127.0.0.1:8000/")

    settings = load_settings()

    assert settings.slash_command == "/vault"
    assert settings.vault_api_url == "http://127.0.0.1:8000"
    assert settings.max_concurrent == 2


# ------------------------------------------------------------------ render


def test_to_mrkdwn_converts_markdown():
    text = "## Setup\n\nUse **workflows** [1] & see [docs](https://x.test/a?b=1&c=2).\n- one\n- two"

    assert to_mrkdwn(text) == (
        "*Setup*\n\nUse *workflows* [1] &amp; see <https://x.test/a?b=1&amp;c=2|docs>."
        "\n• one\n• two"
    )


def test_to_mrkdwn_does_not_double_bold_a_bold_heading():
    assert to_mrkdwn("### **Title**") == "*Title*"


def test_split_paragraphs_keeps_paragraphs_whole_when_they_fit():
    pieces = split_paragraphs("aaa\n\nbbb\n\nccc", limit=8)

    assert pieces == ["aaa\n\nbbb", "ccc"]


def test_split_cuts_a_part_longer_than_the_limit():
    pieces = split_lines("x" * 7, limit=3)

    assert pieces == ["xxx", "xxx", "x"]


def test_sources_text_links_when_url_present():
    sources = [
        Source(id=1, title="Workflows & you", url="https://x.test/w"),
        Source(id=2, title="Notes", url=None),
    ]

    assert sources_text(sources) == (
        "*Sources*\n[1] <https://x.test/w|Workflows &amp; you>\n[2] Notes"
    )


def test_build_message_posts_in_channel_with_sources():
    answer = Answer(text="Use **workflows** [1].", sources=[Source(1, "Workflows", "https://x.test/w")])

    message = build_message("how <do> I?", answer, "U1")

    assert message["response_type"] == "in_channel"
    # The notification preview is plain words, not Markdown.
    assert message["text"] == "Use workflows [1]."
    blocks = message["blocks"]
    assert blocks[0]["elements"][0]["text"] == "<@U1> asked: how &lt;do&gt; I?"
    assert blocks[1]["text"]["text"] == "Use *workflows* [1]."
    assert blocks[2] == {"type": "divider"}
    assert blocks[3]["text"]["text"].startswith("*Sources*")


def test_build_message_caps_the_block_count():
    answer = Answer(text="\n\n".join(["p" * 2900] * 60), sources=[])

    message = build_message("q", answer, "U1")

    assert len(message["blocks"]) == MAX_BLOCKS
    assert "truncated" in message["blocks"][-1]["elements"][0]["text"]


# ------------------------------------------------------------ vault client


def test_parse_answer_success_ignores_unknown_fields_and_bad_sources():
    payload = {
        "answer": "Hello [1]",
        "latency_ms": {"total": 12},
        "sources": [{"id": 1, "title": "A", "url": None, "extra": 1}, "junk", {"id": "2"}],
    }

    answer = parse_answer(payload)

    assert answer.text == "Hello [1]"
    assert answer.sources == [Source(id=1, title="A", url=None)]


def test_parse_answer_raises_on_error_body():
    with pytest.raises(VaultError, match="Service is not ready."):
        parse_answer({"error": {"message": "Service is not ready.", "code": "x"}})


def test_parse_answer_raises_on_wrong_shape():
    with pytest.raises(VaultError):
        parse_answer(["not", "a", "dict"])


def test_ask_sends_non_streaming_request(monkeypatch):
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answer": "42", "sources": []})

    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", client)

    answer = asyncio.run(vault_client.ask("why?", "http://vault.test", 5.0))

    assert answer == Answer(text="42", sources=[])
    assert seen["url"] == "http://vault.test/api/integrations/slack/ask"
    assert seen["body"] == {"question": "why?", "stream": False}


# -------------------------------------------------------------------- main


def test_answer_question_timeout_is_ephemeral(monkeypatch):
    async def timing_out(question, api_url, timeout_seconds, *, service_token):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(main, "ask", timing_out)

    message = asyncio.run(main.answer_question("q", "U1", SETTINGS))

    assert message["response_type"] == "ephemeral"
    assert "too long" in message["text"]


def test_answer_question_api_error_is_ephemeral(monkeypatch):
    async def failing(question, api_url, timeout_seconds, *, service_token):
        raise VaultError("A question is required.")

    monkeypatch.setattr(main, "ask", failing)

    message = asyncio.run(main.answer_question("q", "U1", SETTINGS))

    assert message["response_type"] == "ephemeral"
    assert "A question is required." not in message["text"]
    assert "Please try again shortly." in message["text"]


def test_answer_question_success_is_in_channel(monkeypatch):
    async def answering(question, api_url, timeout_seconds, *, service_token):
        return Answer(text="Yes [1]", sources=[Source(1, "T", "https://x.test")])

    monkeypatch.setattr(main, "ask", answering)

    message = asyncio.run(main.answer_question("q", "U1", SETTINGS))

    assert message["response_type"] == "in_channel"
    assert message["blocks"][1]["text"]["text"] == "Yes [1]"
