"""What a Slack message makes of the Markdown the model writes.

The cases here are the ones a first review found wrong: code blocks being
reformatted, a bold word breaking its heading, external sources looking like
internal ones, and a notification preview full of asterisks.
"""

import asyncio
import functools
import json

import httpx
import pytest

from slack_app import main, vault_client
from slack_app.config import Settings
from slack_app.render import (
    build_message,
    external_notice,
    sources_text,
    split_paragraphs,
    to_mrkdwn,
    to_plain,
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


# ------------------------------------------------------------- code is code


def test_code_block_is_escaped_and_otherwise_untouched():
    text = "Run:\n\n```bash\n# install the CLI\n- not a bullet\nnpm i -g x **y** <z>\n```"

    assert to_mrkdwn(text) == (
        "Run:\n\n```\n# install the CLI\n- not a bullet\nnpm i -g x **y** &lt;z&gt;\n```"
    )


def test_inline_code_is_not_reformatted():
    assert to_mrkdwn("Use `--flag **x**` and `# not a heading`") == (
        "Use `--flag **x**` and `# not a heading`"
    )


def test_an_unclosed_fence_runs_to_the_end_and_is_closed():
    assert to_mrkdwn("text\n```py\n# comment\n- dash") == "text\n```\n# comment\n- dash\n```"


# ----------------------------------------------------------------- prose


def test_bold_inside_a_heading_does_not_break_it():
    assert to_mrkdwn("## Setting up a **workflow**") == "*Setting up a workflow*"


def test_italic_becomes_underscore_not_bold():
    assert to_mrkdwn("some *italic* and **bold** and __also bold__") == (
        "some _italic_ and *bold* and *also bold*"
    )


def test_a_star_bullet_is_not_an_italic_marker():
    assert to_mrkdwn("* one *x*\n* two") == "• one _x_\n• two"


def test_a_table_becomes_a_padded_monospace_block():
    text = "| Col A | Col B |\n|---|---|\n| 1 | 22 |\n\nAfter."

    assert to_mrkdwn(text) == "```\nCol A | Col B\n1     | 22\n```\n\nAfter."


def test_quotes_and_strikethrough():
    assert to_mrkdwn("> quoted ~~gone~~") == "> quoted ~gone~"


# --------------------------------------------------------------- splitting


def test_split_keeps_a_fenced_block_whole_across_blank_lines():
    text = "intro\n```\na\n\nb\n```\nafter"

    # The fence is 12 characters and would not fit beside "intro" in 15, so
    # it stands alone; the blank line inside it is not a paragraph break.
    assert split_paragraphs(text, limit=15) == ["intro", "```\na\n\nb\n```", "after"]


def test_split_refences_a_code_block_it_has_to_cut():
    text = "```\n" + "x" * 50 + "\n```"

    pieces = split_paragraphs(text, limit=30)

    assert len(pieces) > 1
    for piece in pieces:
        assert piece.startswith("```\n") and piece.endswith("\n```")
        assert len(piece) <= 30
    assert "".join(p[4:-4] for p in pieces) == "x" * 50


# -------------------------------------------------------------- the message


def test_notification_preview_is_plain_text():
    answer = Answer(text="## Setup\n\nUse **workflows** [1], see [docs](https://x.test).\n```sh\nls\n```", sources=[])

    message = build_message("q", answer, "U1")

    assert message["text"] == "Setup Use workflows [1], see docs. ls"


def test_external_sources_are_labelled_in_the_list_and_above_the_answer():
    sources = [
        Source(1, "Internal", "https://kb.test/a"),
        Source(2, "Public page", "https://web.test/b", external=True),
    ]
    answer = Answer(text="Mixed [1][2].", sources=sources)

    message = build_message("q", answer, "U1")

    notice = message["blocks"][1]
    assert notice["type"] == "context"
    assert "externally sourced" in notice["elements"][0]["text"].lower()
    assert message["text"].startswith("[External] ")
    listing = message["blocks"][-1]["text"]["text"]
    assert "[1] <https://kb.test/a|Internal>\n" in listing
    assert "[2] <https://web.test/b|Public page>  _(external: public web page)_" in listing


def test_wholly_external_answer_says_so():
    notice = external_notice([Source(1, "P", "https://w", external=True)])
    assert notice and notice.startswith(":globe_with_meridians: *Externally sourced.*")
    assert external_notice([Source(1, "I", None)]) is None
    assert "external" not in sources_text([Source(1, "I", None)])


def test_plain_text_strips_markup_but_keeps_words():
    assert to_plain("**a** *b* [c](https://d) `e` ~~f~~\n# g\n- h") == "a b c e f\ng\nh"


# ------------------------------------------------------- the client's errors


def test_source_carries_whether_it_is_external():
    answer = parse_answer({"answer": "x", "sources": [
        {"id": 1, "title": "A", "url": None, "source": "internal"},
        {"id": 2, "title": "B", "url": "https://b", "source": "external"},
        {"id": 3, "title": "C", "url": None},
    ]})

    assert [s.external for s in answer.sources] == [False, True, False]


def test_a_refusal_keeps_its_reason_and_code(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {
            "message": "In Slack, The Vault answers from the documentation only.",
            "code": "invalid_request",
        }})

    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", client)

    with pytest.raises(VaultError) as raised:
        asyncio.run(vault_client.ask("/clickup x", "http://vault.test", 5.0))

    assert raised.value.is_invalid_request
    assert raised.value.status == 400
    assert raised.value.message.startswith("In Slack, The Vault answers")


def test_a_non_json_failure_is_a_plain_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>bad gateway</html>")

    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", client)

    with pytest.raises(VaultError) as raised:
        asyncio.run(vault_client.ask("q", "http://vault.test", 5.0))

    assert not raised.value.is_invalid_request
    assert raised.value.status == 502


def test_a_refusal_reaches_the_asker_and_raises_no_alert(monkeypatch):
    async def refusing(question, api_url, timeout_seconds, *, service_token):
        raise VaultError("Ask those in the browser.", code="invalid_request", status=400)

    alerts: list[dict] = []

    async def alert(settings, **kwargs):
        alerts.append(kwargs)

    monkeypatch.setattr(main, "ask", refusing)
    monkeypatch.setattr(main, "report_failure", alert)

    message = asyncio.run(main.answer_question("/clickup q", "U1", SETTINGS))

    assert message == {"response_type": "ephemeral", "text": "Ask those in the browser."}
    assert alerts == []


def test_other_errors_are_still_generic_and_alerted(monkeypatch):
    async def failing(question, api_url, timeout_seconds, *, service_token):
        raise VaultError("stack trace details", code="graph_failed", status=500)

    alerts: list[dict] = []

    async def alert(settings, **kwargs):
        alerts.append(kwargs)

    monkeypatch.setattr(main, "ask", failing)
    monkeypatch.setattr(main, "report_failure", alert)

    message = asyncio.run(main.answer_question("q", "U1", SETTINGS))

    assert "stack trace" not in message["text"]
    assert alerts and alerts[0]["kind"] == "api_response"


def test_ask_still_sends_the_service_shape(monkeypatch):
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answer": "42", "sources": []})

    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(vault_client.httpx, "AsyncClient", client)

    asyncio.run(vault_client.ask("why?", "http://vault.test", 5.0))

    assert seen["body"] == {"question": "why?", "stream": False}
