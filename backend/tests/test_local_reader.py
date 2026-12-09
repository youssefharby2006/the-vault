"""The local reader: windows, the JSON it tolerates, and what it counts."""

from __future__ import annotations

import importlib
import json

import pytest

from attachments import config
from attachments.local_reader import LocalReader, _parse, _windows
from documents.model import ParsedDocument
from LLM.model import GenerationRequest, GenerationResponse


class Scripted:
    """Answers each call with the next scripted reply, recording the requests."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return GenerationResponse(text=reply, model="m", input_tokens=1, output_tokens=1, finish_reason="stop")

    def stream(self, request):
        yield ""

    def health(self):
        return True


def doc(content, name="handover.txt"):
    return ParsedDocument(name=name, file_type="txt", content=content, metadata={})


class TestReading:
    def test_passages_come_back_deduplicated_and_the_request_is_shaped_for_extraction(self):
        server = Scripted(['{"passages": ["Go-live is 14 October.", "go-live is 14 october."]}'])
        result = LocalReader(server).read(doc("Go-live is 14 October."), "when is go-live")
        assert result.passages == ["Go-live is 14 October."]
        assert result.windows == 1 and result.unreadable_windows == 0
        [request] = server.requests
        assert request.think is False and request.temperature == 0.0
        assert "when is go-live" in request.messages[-1].content
        assert "handover.txt" in request.messages[-1].content

    def test_a_long_document_is_read_in_overlapping_windows(self, monkeypatch):
        monkeypatch.setattr(config, "WINDOW_CHARS", 100)
        monkeypatch.setattr(config, "WINDOW_OVERLAP", 20)
        text = "x" * 250
        assert [len(w) for w in _windows(text)] == [100, 100, 90]
        server = Scripted(['{"passages": ["a"]}', '{"passages": []}', '["b"]'])
        result = LocalReader(server).read(doc(text), "q")
        assert result.passages == ["a", "b"] and result.windows == 3

    def test_an_unreadable_reply_or_a_failed_call_costs_the_window_not_the_file(self):
        server = Scripted(["I could not find anything.", RuntimeError("ollama down"), '{"passages": ["c"]}'])
        from attachments import config as cfg
        cfg_chars = cfg.WINDOW_CHARS
        try:
            cfg.WINDOW_CHARS, cfg.WINDOW_OVERLAP = 10, 0
            result = LocalReader(server).read(doc("a" * 30), "q")
        finally:
            cfg.WINDOW_CHARS = cfg_chars
        assert result.windows == 3 and result.unreadable_windows == 2
        assert result.passages == ["c"]


class TestParsing:
    def test_fenced_bare_list_and_object_all_work(self):
        assert _parse('```json\n{"passages": ["a"]}\n```') == ["a"]
        assert _parse('["a", "b"]') == ["a", "b"]
        assert _parse('Here you go: {"passages": ["a"]} done') == ["a"]

    def test_prose_and_wrong_shapes_are_unusable(self):
        assert _parse("nothing relevant") is None
        assert _parse(json.dumps({"evidence": ["a"]})) is None
        assert _parse("42") is None

    def test_non_strings_and_blanks_are_dropped(self):
        assert _parse('{"passages": ["a", "", 3, null, "  b  "]}') == ["a", "  b  "]

    def test_a_table_row_given_as_an_object_is_kept_as_text(self):
        """The prompt asks for a row with its column names, and a model may
        send it as an object. It was dropped, and the sheet that held the
        answer was reported as having nothing relevant."""
        assert _parse('{"passages": [{"Segment": "Enterprise", "Q3 leads": 412}]}') == [
            "Segment: Enterprise; Q3 leads: 412"
        ]
        assert _parse('{"passages": [["Enterprise", 412]]}') == ["Enterprise, 412"]

    def test_passages_with_nothing_usable_make_the_window_unreadable(self):
        assert _parse('{"passages": [3]}') is None
        assert _parse('{"passages": ["", null]}') == []
        assert _parse('{"passages": []}') == []
        result = LocalReader(Scripted(['{"passages": [3]}'])).read(doc("short"), "q")
        assert result.windows == 1 and result.unreadable_windows == 1


class TestWindowSettings:
    """A window that cannot advance made one model call per character."""

    @pytest.fixture(autouse=True)
    def restore(self, monkeypatch):
        yield
        monkeypatch.undo()
        importlib.reload(config)

    @pytest.mark.parametrize("chars, overlap", [
        ("0", "0"), ("-5", "0"), ("5000", "5000"), ("5000", "6000"), ("5000", "-1"),
    ])
    def test_a_window_that_cannot_advance_is_refused_at_startup(self, monkeypatch, chars, overlap):
        monkeypatch.setenv("ATTACHMENT_WINDOW_CHARS", chars)
        monkeypatch.setenv("ATTACHMENT_WINDOW_OVERLAP", overlap)
        with pytest.raises(RuntimeError, match="ATTACHMENT_WINDOW_"):
            importlib.reload(config)

    def test_a_sound_window_loads(self, monkeypatch):
        monkeypatch.setenv("ATTACHMENT_WINDOW_CHARS", "4000")
        monkeypatch.setenv("ATTACHMENT_WINDOW_OVERLAP", "0")
        reloaded = importlib.reload(config)
        assert (reloaded.WINDOW_CHARS, reloaded.WINDOW_OVERLAP) == (4000, 0)
