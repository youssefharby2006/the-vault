"""Claude first, Gemini when Claude cannot answer.

Everything here runs on fakes: a scripted primary that fails the way the Claude
CLI fails, and Gemini behind httpx.MockTransport. Nothing spawns `claude` and
nothing reaches Google.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from claude import fallback
from claude.fallback import FallbackClient, classify, with_backup
from claude.model import ClaudeRequest, ClaudeResponse
from gemini.client import GeminiClient, GeminiError, Pacer

REQUEST = ClaudeRequest("What is a workflow?", "planner", 30)


def failed(message: str) -> ClaudeResponse:
    return ClaudeResponse(text="", success=False, error=message)


class ScriptedClaude:
    """Answers each call with the next scripted outcome.

    For `run`: a string is a success, a ClaudeResponse is returned as is.
    For `stream`: an exception is raised at once; a list is streamed, and an
    exception inside it is raised at that point.
    """

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def run(self, request):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, str):
            return ClaudeResponse(text=outcome, success=True)
        return outcome

    def stream(self, request):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        for chunk in outcome:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


class FakeBackup:
    provider = "gemini"
    model = "fake-flash"

    def __init__(self, *, fail: str | None = None):
        self.fail = fail
        self.calls = 0

    async def run(self, request):
        self.calls += 1
        if self.fail:
            return failed(self.fail)
        return ClaudeResponse(text="From the backup.", success=True)

    def stream(self, request):
        self.calls += 1
        yield from ["From ", "the backup."]


@pytest.fixture(autouse=True)
def claude_is_installed(monkeypatch):
    monkeypatch.setattr(fallback.shutil, "which", lambda _command: "/usr/bin/claude")


def run(client, request=REQUEST):
    return asyncio.run(client.run(request))


# ------------------------------------------------------------------ classify


@pytest.mark.parametrize(
    "said, reason",
    [
        ("You've hit your session limit · resets 5pm", fallback.LIMIT),
        ("You've hit your weekly limit", fallback.LIMIT),
        ("Request rejected (429)", fallback.LIMIT),
        ("Credit balance is too low", fallback.LIMIT),
        ("API Error: Repeated 529 Overloaded errors", fallback.OVERLOADED),
        ("API Error: 500 Internal server error", fallback.SERVER_ERROR),
        ("Claude process exceeded 600 seconds.", fallback.TIMEOUT),
        ("Invalid API key · Please run /login", fallback.FAILED),
    ],
)
def test_what_the_cli_said_names_the_reason(said, reason):
    assert classify(said) == reason


def test_a_missing_command_is_its_own_reason():
    assert classify("anything at all", command_found=False) == fallback.MISSING


# ----------------------------------------------------------------------- run


def test_a_claude_answer_never_touches_the_backup():
    claude, backup = ScriptedClaude("From Claude."), FakeBackup()

    response = run(FallbackClient(claude, backup))

    assert response.text == "From Claude."
    assert backup.calls == 0


def test_a_usage_limit_goes_straight_to_the_backup():
    """Asking Claude again seconds later cannot succeed, so it is not asked."""
    claude = ScriptedClaude(failed("You've hit your session limit"))
    backup = FakeBackup()

    response = run(FallbackClient(claude, backup))

    assert response.success and response.text == "From the backup."
    assert claude.calls == 1


def test_a_limit_on_stdout_is_still_recognised():
    """The CLI client puts stdout in `text`, and the message can land there."""
    claude = ScriptedClaude(
        ClaudeResponse(text="You've hit your weekly limit", success=False, error="")
    )

    run(FallbackClient(claude, backup := FakeBackup()))

    assert claude.calls == 1 and backup.calls == 1


def test_an_overload_is_retried_on_claude_first():
    claude = ScriptedClaude(failed("API Error: Repeated 529 Overloaded errors"), "Second try.")
    backup = FakeBackup()

    response = run(FallbackClient(claude, backup))

    assert response.text == "Second try."
    assert claude.calls == 2 and backup.calls == 0


def test_a_server_error_twice_goes_to_the_backup():
    claude = ScriptedClaude(
        failed("API Error: 500 Internal server error"),
        failed("API Error: 500 Internal server error"),
    )
    backup = FakeBackup()

    response = run(FallbackClient(claude, backup))

    assert response.text == "From the backup."
    assert claude.calls == 2


def test_a_timeout_is_not_retried_again():
    """The CLI client has already retried it once."""
    claude = ScriptedClaude(failed("Claude process exceeded 600 seconds."))

    run(FallbackClient(claude, backup := FakeBackup()))

    assert claude.calls == 1 and backup.calls == 1


def test_no_claude_on_the_machine_goes_to_the_backup(monkeypatch):
    monkeypatch.setattr(fallback.shutil, "which", lambda _command: None)
    claude = ScriptedClaude(failed("[WinError 2] The system cannot find the file"))

    response = run(FallbackClient(claude, FakeBackup()))

    assert response.text == "From the backup."


def test_when_both_fail_the_error_says_so():
    claude = ScriptedClaude(failed("You've hit your session limit"))
    backup = FakeBackup(fail="The backup model is at its request limit.")

    response = run(FallbackClient(claude, backup))

    assert not response.success
    assert "Claude could not answer (limit)" in response.error
    assert "request limit" in response.error


def test_without_a_backup_the_client_is_unchanged():
    claude = ScriptedClaude()

    assert with_backup(claude, None) is claude


# -------------------------------------------------------------------- stream


def streamed(client):
    return "".join(client.stream(REQUEST))


def test_a_stream_that_fails_before_its_first_word_switches():
    claude = ScriptedClaude(RuntimeError("You've hit your session limit"))

    assert streamed(FallbackClient(claude, FakeBackup())) == "From the backup."


def test_a_stream_that_fails_mid_answer_is_not_switched():
    """Half of one answer followed by all of another is worse than an honest stop."""
    claude = ScriptedClaude(["The answer ", RuntimeError("API Error: 500")])
    backup = FakeBackup()

    chunks = []
    with pytest.raises(RuntimeError):
        for chunk in FallbackClient(claude, backup).stream(REQUEST):
            chunks.append(chunk)

    assert chunks == ["The answer "]
    assert backup.calls == 0


def test_an_overloaded_stream_is_retried_on_claude_first():
    claude = ScriptedClaude(RuntimeError("Overloaded"), ["Second ", "try."])
    backup = FakeBackup()

    assert streamed(FallbackClient(claude, backup)) == "Second try."
    assert backup.calls == 0


# -------------------------------------------------------------------- gemini


def gemini(handler, *, per_minute=100) -> GeminiClient:
    return GeminiClient(
        api_key="test-key",
        model="gemini-test",
        pacer=Pacer(per_minute, 2),
        transport=httpx.MockTransport(handler),
    )


def answer(text: str, **extra) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, **extra}]}


def test_gemini_answers_and_the_key_stays_out_of_the_url():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["prompt"] = json.loads(request.content)["contents"][0]["parts"][0]["text"]
        return httpx.Response(200, json=answer("A workflow automates tasks."))

    response = run(gemini(handler))

    assert response.success and response.text == "A workflow automates tasks."
    assert seen["key"] == "test-key"
    assert "test-key" not in seen["url"]
    assert seen["url"].endswith("/gemini-test:generateContent")
    assert seen["prompt"] == REQUEST.prompt


def test_gemini_thoughts_are_not_part_of_the_answer():
    def handler(request):
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [
                {"text": "thinking...", "thought": True},
                {"text": "The answer."},
            ]}}]},
        )

    assert run(gemini(handler)).text == "The answer."


def test_gemini_waits_once_when_google_says_how_long():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {
                "code": 429,
                "message": "Resource exhausted.",
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                             "retryDelay": "0.01s"}],
            }})
        return httpx.Response(200, json=answer("After waiting."))

    assert run(gemini(handler)).text == "After waiting."
    assert calls["n"] == 2


def test_gemini_does_not_wait_out_a_long_quota():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {
            "message": "Quota exceeded for the day.",
            "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                         "retryDelay": "3600s"}],
        }})

    response = run(gemini(handler))

    assert not response.success
    assert "request limit" in response.error
    assert calls["n"] == 1


def test_gemini_refusing_the_prompt_is_a_failure():
    def handler(request):
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    response = run(gemini(handler))

    assert not response.success and "SAFETY" in response.error


def test_gemini_streams_its_chunks_and_skips_the_empty_last_one():
    body = (
        'data: {"candidates": [{"content": {"parts": [{"text": "1\\n2"}]}}]}\n\n'
        'data: {"candidates": [{"content": {"parts": [{"text": "\\n3"}]}}]}\n\n'
        'data: {"candidates": [{"content": {"parts": [{"text": "", '
        '"thoughtSignature": "abc"}]}, "finishReason": "STOP"}]}\n\n'
    )

    def handler(request):
        assert request.url.params.get("alt") == "sse"
        return httpx.Response(200, content=body.encode())

    assert "".join(gemini(handler).stream(REQUEST)) == "1\n2\n3"


def test_a_gemini_stream_with_no_text_raises():
    def handler(request):
        return httpx.Response(200, content=b'data: {"candidates": []}\n\n')

    with pytest.raises(GeminiError):
        "".join(gemini(handler).stream(REQUEST))


# ----------------------------------------------------------- query expansion


def test_expansion_through_the_shared_client_appends_its_keywords():
    from retrieve.hybrid_retriever import HybridRetriever

    expanded = HybridRetriever._expand_through(
        lambda prompt: " workflow enrollment trigger ", "the prompt", "a question"
    )

    assert expanded == "a question workflow enrollment trigger"


def test_expansion_that_fails_or_says_nothing_searches_the_question_as_typed():
    """Expansion is an optimisation. A failed model call must not fail a search."""
    from retrieve.hybrid_retriever import HybridRetriever

    def broken(prompt):
        raise RuntimeError("Claude could not answer and neither could the backup")

    assert HybridRetriever._expand_through(broken, "p", "a question") == "a question"
    assert HybridRetriever._expand_through(lambda p: "  ", "p", "a question") == "a question"


# --------------------------------------------------------------------- pacer


def test_the_pacer_holds_the_rate_across_the_window():
    now = {"t": 0.0}
    pacer = Pacer(2, 2, clock=lambda: now["t"])

    assert pacer.reserve() == 0
    assert pacer.reserve() == 0
    # The third start in the same minute waits for the first to age out.
    assert pacer.reserve() == pytest.approx(60)
    assert pacer.reserve() == pytest.approx(60)
    # And the fifth for the third.
    assert pacer.reserve() == pytest.approx(120)


def test_the_pacer_forgets_starts_older_than_a_minute():
    now = {"t": 0.0}
    pacer = Pacer(1, 1, clock=lambda: now["t"])

    pacer.reserve()
    now["t"] = 61.0

    assert pacer.reserve() == 0
