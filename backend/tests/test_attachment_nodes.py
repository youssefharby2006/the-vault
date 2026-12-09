"""The two graph nodes behind `/attachment`, with the local models faked."""

from __future__ import annotations

import asyncio

from attachments.fetch import CannotOpen
from attachments.local_reader import ReadResult
from attachments.model import Reference
from attachments.route import AttachmentRoute
from documents.model import ParsedDocument
from LLM.model import Evidence
from orchestration.nodes import answer_per_query as answer_module
from orchestration.nodes import read_attachments as read_module
from orchestration.nodes.answer_from_attachments import AnswerFromAttachmentsNode
from orchestration.nodes.read_attachments import ReadAttachmentsNode


class FakeReader:
    """The local reader: returns the document's text as the one passage, tagged
    with the question, so a test can see each question got its own pass."""

    def __init__(self, fail_on=None, unreadable_on=None):
        self.asked = []
        self.fail_on = fail_on
        self.unreadable_on = unreadable_on

    def read(self, document, question):
        self.asked.append(question)
        if question == self.fail_on:
            raise RuntimeError("reader hiccup")
        if question == self.unreadable_on:
            return ReadResult(passages=[], windows=2, unreadable_windows=2)
        return ReadResult(passages=[f"{document.content} :: {question}"], windows=1)


class FakeOpener:
    def __init__(self, documents):
        self.documents = documents
        self.opened = []

    def open(self, reference):
        self.opened.append(reference.reference_id)
        result = self.documents[reference.reference_id]
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        pass


class FakeStore:
    def __init__(self):
        self.marked = []

    def mark_opened(self, reference_id, status):
        self.marked.append((reference_id, status))


class FakeGeneration:
    def __init__(self, pieces):
        self.pieces = pieces
        self.seen = []

    def stream_answer(self, question, evidence, history=None, *, first_marker=1, markers=None, max_tokens=1024, extra_rules=None):
        self.seen.append((question, evidence, list(markers) if markers is not None else None))
        self.max_tokens = max_tokens
        yield from self.pieces


def ref(rid, provider="google_sheets", url=None, title=None, kind="link"):
    return Reference(
        reference_id=rid, task_id="t1", task_url="https://app.clickup.com/t/t1", task_name="Northwind // Reports",
        list_id="l", list_name="L", kind=kind, provider=provider, title=title or f"{rid} sheet",
        url=url or f"https://docs.google.com/spreadsheets/d/{rid}", found_in="description",
    ).as_state()


def doc(content, name="doc.txt"):
    return ParsedDocument(name=name, file_type="txt", content=content, metadata={})


def route(opener, generation=None, reader=None):
    return AttachmentRoute(
        opener=opener, reader=reader or FakeReader(),
        generation_service=generation or FakeGeneration([]), store=FakeStore(),
    )


class TestReadNode:
    def test_every_readable_reference_is_opened_and_read_on_this_machine(self):
        opener = FakeOpener({"a": doc("Northwind agreed to phase one."), "b": doc("Northwind budget is 42.")})
        reader = FakeReader()
        r = route(opener, reader=reader)

        out = asyncio.run(ReadAttachmentsNode(r).run({
            "question": "what did Northwind agree to",
            "attachments": [ref("a"), ref("b")],
        }))

        assert opener.opened == ["a", "b"]
        assert reader.asked == ["what did Northwind agree to"] * 2
        assert out["attachments_read"] == 2 and out["attachment_failures"] == []
        texts = [e.text.split(" :: ")[0] for e in out["evidence"]]
        assert texts == ["Northwind agreed to phase one.", "Northwind budget is 42."]
        assert [e.title for e in out["evidence"]] == ["a sheet", "b sheet"], "real titles: nothing is redacted"
        assert [e.url for e in out["evidence"]] == ["https://docs.google.com/spreadsheets/d/a", "https://docs.google.com/spreadsheets/d/b"]
        assert "entity_registry" not in out and "safe_question" not in out, "nothing is redacted, so nothing to restore"
        assert r.store.marked == [("a", "ok"), ("b", "ok")]

    def test_a_failure_is_recorded_and_the_rest_continue(self):
        opener = FakeOpener({"a": CannotOpen("is a dead link (HTTP 404)"), "b": doc("Northwind budget is 42.")})
        r = route(opener)
        out = asyncio.run(ReadAttachmentsNode(r).run({"question": "budget?", "attachments": [ref("a"), ref("b")]}))

        assert out["attachments_read"] == 1
        [failure] = out["attachment_failures"]
        assert failure["reference_id"] == "a" and "dead link" in failure["reason"]
        assert r.store.marked[0] == ("a", "failed: is a dead link (HTTP 404)")

    def test_an_unreadable_kind_is_never_opened(self):
        opener = FakeOpener({})
        out = asyncio.run(ReadAttachmentsNode(route(opener)).run({
            "question": "q", "attachments": [ref("l", provider="loom", url="https://www.loom.com/share/x")],
        }))
        assert opener.opened == []
        assert "cannot be read as text" in out["attachment_failures"][0]["reason"]

    def test_a_reader_that_understood_no_window_is_a_failure_not_silence(self):
        out = asyncio.run(ReadAttachmentsNode(route(FakeOpener({"a": doc("x")}), reader=FakeReader(unreadable_on="q"))).run({
            "question": "q", "attachments": [ref("a")],
        }))
        assert out["attachments_read"] == 0
        assert "returned nothing usable" in out["attachment_failures"][0]["reason"]

    def test_no_route_refuses_everything_with_a_reason(self):
        out = asyncio.run(ReadAttachmentsNode(None).run({"question": "q", "attachments": [ref("a")]}))
        assert out["evidence"] == []
        assert "switched off" in out["attachment_failures"][0]["reason"]

    def test_progress_is_reported_per_attachment(self, monkeypatch):
        events = []
        monkeypatch.setattr(read_module, "_stream_writer", lambda: events.append)
        opener = FakeOpener({"a": doc("x"), "b": doc("y")})
        asyncio.run(ReadAttachmentsNode(route(opener)).run({"question": "q", "attachments": [ref("a"), ref("b")]}))
        messages = [e["data"]["message"] for e in events if e["event"] == "stage"]
        assert any("1 of 2" in m for m in messages) and any("2 of 2" in m for m in messages)


class TestSeveralQuestions:
    def test_each_question_is_asked_of_each_opened_attachment_once(self):
        opener = FakeOpener({"a": doc("Northwind phase one"), "b": doc("Northwind budget 42")})
        reader = FakeReader()
        out = asyncio.run(ReadAttachmentsNode(route(opener, reader=reader)).run({
            "question": "ignored when queries are given",
            "queries": ["what is the phase", "what is the budget"],
            "attachments": [ref("a"), ref("b")],
        }))

        assert "safe_queries" not in out
        assert reader.asked == ["what is the phase", "what is the budget"] * 2
        assert opener.opened == ["a", "b"], "each attachment opened once, not once per question"
        by_query = out["evidence_by_query"]
        assert [len(group) for group in by_query] == [2, 2]
        assert all(e.text.endswith(":: what is the phase") for e in by_query[0])
        assert all(e.text.endswith(":: what is the budget") for e in by_query[1])
        assert len(out["evidence"]) == 4, "the union, for the log and the origin summary"
        assert out["attachments_read"] == 2

    def test_a_reader_failure_on_one_question_does_not_lose_the_others(self):
        out = asyncio.run(ReadAttachmentsNode(route(FakeOpener({"a": doc("x")}), reader=FakeReader(fail_on="second"))).run({
            "queries": ["first", "second"], "attachments": [ref("a")],
        }))
        assert [len(g) for g in out["evidence_by_query"]] == [1, 0]
        assert out["attachments_read"] == 1
        assert "question 2" in out["attachment_failures"][0]["reason"]

    def test_one_answer_per_question_on_one_source_list(self, monkeypatch):
        """One entry per document, not per passage, and one number for it.

        A file read window by window yields a passage per window. Numbering
        those separately put twenty-five identical links under one answer.
        """
        tokens = []
        monkeypatch.setattr(answer_module, "_stream_writer", lambda: tokens.append)
        generation = FakeGeneration(["Northwind says so."])
        out = AnswerFromAttachmentsNode(generation).run({
            "queries": ["first question", "second question"],
            "evidence_by_query": [
                [Evidence(source="internal", title="t", url="https://x.y/a", text="a"),
                 Evidence(source="internal", title="t", url="https://x.y/a", text="b")],
                [Evidence(source="internal", title="t", url="https://x.y/a", text="c")],
            ],
            "attachment_failures": [], "attachments_read": 1,
            "attachments": [{"url": "https://x.y/a", "title": "a.txt"}],
        })

        assert [s["id"] for s in out["sources"]] == [1], "three passages, one document"
        assert {s["title"] for s in out["sources"]} == {"a.txt"}
        assert [markers for _, _, markers in generation.seen] == [[1, 1], [1]], \
            "every passage carries its document's number, in both answers"
        assert [q for q, _, _ in generation.seen] == ["first question", "second question"], "as typed"
        assert generation.seen[1][1][0].text == "c"
        text = out["final_answer"]
        assert text.startswith("**1. first question**\n\nNorthwind says so.")
        assert "\n\n**2. second question**\n\nNorthwind says so." in text
        [sources_event] = [e for e in tokens if e["event"] == "sources"]
        assert len(sources_event["data"]["sources"]) == 1

    def test_different_documents_keep_different_numbers(self):
        generation = FakeGeneration(["done."])
        out = AnswerFromAttachmentsNode(generation).run({
            "queries": ["one question"],
            "evidence_by_query": [[
                Evidence(source="internal", title="t", url="https://x.y/a", text="a1"),
                Evidence(source="internal", title="t", url="https://x.y/b", text="b1"),
                Evidence(source="internal", title="t", url="https://x.y/a", text="a2"),
            ]],
            "attachment_failures": [], "attachments_read": 2,
            "attachments": [{"url": "https://x.y/a", "title": "a.txt"},
                            {"url": "https://x.y/b", "title": "b.txt"}],
        })

        assert [s["url"] for s in out["sources"]] == ["https://x.y/a", "https://x.y/b"]
        assert generation.seen[0][2] == [1, 2, 1], "back to the first document is back to [1]"

    def test_a_question_with_no_evidence_still_gets_its_own_answer(self):
        out = AnswerFromAttachmentsNode(FakeGeneration(["found."])).run({
            "queries": ["a", "b"],
            "evidence_by_query": [[Evidence(source="internal", title="t", url=None, text="x")], []],
            "attachment_failures": [], "attachments_read": 2,
        })
        assert "**1. a**\n\nfound." in out["final_answer"]
        assert "**2. b**\n\nRead 2 attachments and found nothing" in out["final_answer"]

    def test_a_single_question_keeps_the_plain_shape(self):
        out = AnswerFromAttachmentsNode(FakeGeneration(["plain."])).run({
            "queries": ["only"],
            "evidence_by_query": [[Evidence(source="internal", title="t", url=None, text="x")]],
            "attachment_failures": [], "attachments_read": 1,
        })
        assert out["final_answer"] == "plain."


class TestAnswerNode:
    def test_tokens_reach_the_page_exactly_as_generated(self, monkeypatch):
        """Nothing is redacted on this route, so nothing is restored: every
        piece the writer produces is streamed unchanged, and the writer sees
        the question as typed."""
        tokens = []
        monkeypatch.setattr(answer_module, "_stream_writer", lambda: tokens.append)

        generation = FakeGeneration(["Northwind agreed", " on Thursday [1] see https://x.y/budget", "."])
        node = AnswerFromAttachmentsNode(generation)
        out = node.run({
            "question": "what did Northwind agree to",
            "evidence": [Evidence(source="internal", title="Northwind budget", url="https://x.y/budget", text="t")],
            "attachment_failures": [], "attachments_read": 1,
        })

        assert out["final_answer"] == "Northwind agreed on Thursday [1] see https://x.y/budget."
        streamed = [e["data"]["text"] for e in tokens if e["event"] == "token"]
        assert streamed == generation.pieces, "forwarded piece by piece, untouched"
        assert out["sources"] == [{"id": 1, "title": "Northwind budget", "source": "internal", "url": "https://x.y/budget"}]
        assert generation.seen[0][0] == "what did Northwind agree to", "the question as typed is what the writer sees"
        assert generation.max_tokens == 4096, "a whole-file answer gets more room than a corpus answer"

    def test_the_citation_carries_the_files_own_title(self):
        """The reference's title, looked up by its link, rather than whatever
        label the reader put on the evidence."""
        out = AnswerFromAttachmentsNode(FakeGeneration(["ok"])).run({
            "question": "q",
            "evidence": [Evidence(source="internal", title="handover (window 3)", url="https://x.y/handover.txt", text="t")],
            "attachment_failures": [], "attachments_read": 1,
            "attachments": [{"url": "https://x.y/handover.txt", "title": "Northwind handover.txt"}],
        })
        assert out["sources"][0]["title"] == "Northwind handover.txt"
        assert out["sources"][0]["url"] == "https://x.y/handover.txt"

    def test_what_could_not_be_read_ends_the_answer(self):
        node = AnswerFromAttachmentsNode(FakeGeneration(["Fine."]))
        out = node.run({
            "question": "q", "evidence": [Evidence(source="internal", title="t", url=None, text="x")],
            "attachment_failures": [{"label": "deck.pptx", "reason": "cannot be read", "url": "https://u"}],
            "attachments_read": 1,
        })
        assert out["final_answer"].startswith("Fine.")
        assert "Not read:" in out["final_answer"] and "deck.pptx: cannot be read (https://u)" in out["final_answer"]

    def test_nothing_found_says_how_many_were_read(self):
        out = AnswerFromAttachmentsNode(FakeGeneration(["never"])).run({
            "question": "q", "evidence": [], "attachment_failures": [], "attachments_read": 3,
        })
        assert out["final_answer"].startswith("Read 3 attachments and found nothing")

    def test_no_generation_service_says_so(self):
        out = AnswerFromAttachmentsNode(None).run({"question": "q", "evidence": [], "attachment_failures": [], "attachments_read": 0})
        assert "not configured" in out["final_answer"]
