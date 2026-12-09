"""The `/attachment` command: parsing, and the rules that decide what opens."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from attachments.model import Reference, TaskFacts, TaskNotFound, TaskOutOfScope
from attachments.request import AttachmentRequestError, parse_request, resolve

UUID = "3c0bb85f-7bac-4f75-8276-6a44bfa45c29"
TASK_URL = "https://app.clickup.com/t/868j1zcc7"


def ref(task="868j1zcc7", rid="r1", url="https://docs.google.com/spreadsheets/d/abc",
        provider="google_sheets", removed=None, title="Budget"):
    return Reference(
        reference_id=rid, task_id=task, task_url=f"https://app.clickup.com/t/{task}",
        task_name=f"Task {task}", list_id="l", list_name="List", kind="link",
        provider=provider, title=title, url=url, found_in="description", removed_at=removed,
    )


class TestParsing:
    def test_a_task_url_an_attachment_url_and_a_question(self):
        parsed = parse_request(f"{TASK_URL} https://docs.google.com/spreadsheets/d/abc/edit#gid=0 what is the Q3 total")
        assert parsed.task_refs == ["868j1zcc7"]
        assert parsed.attachment_refs == ["https://docs.google.com/spreadsheets/d/abc/edit#gid=0"]
        assert parsed.queries == ["what is the Q3 total"]

    def test_bare_ids_are_recognised(self):
        parsed = parse_request(f"868j1zcc7 {UUID}.png what does it show")
        assert parsed.task_refs == ["868j1zcc7"]
        assert parsed.attachment_refs == [f"{UUID}.png"]
        assert parsed.queries == ["what does it show"]

    def test_custom_task_ids_and_team_scoped_urls(self):
        assert parse_request("task:PROJ-12 status").task_refs == ["PROJ-12"]
        assert parse_request("https://app.clickup.com/t/36010450/PROJ-12 status").task_refs == ["PROJ-12"]
        bare = parse_request("PROJ-12 status")
        assert bare.task_refs == [] and bare.queries == ["PROJ-12 status"]

    def test_ordinary_words_are_never_mistaken_for_ids(self):
        parsed = parse_request("what does the hubspot workflow do with segments1 and 2026 leads")
        assert parsed.task_refs == [] and parsed.attachment_refs == []
        assert parsed.queries == ["what does the hubspot workflow do with segments1 and 2026 leads"]

    def test_explicit_prefixes_win_over_shape(self):
        parsed = parse_request("task:whatever file:something-odd what is it")
        assert parsed.task_refs == ["whatever"]
        assert parsed.attachment_refs == ["something-odd"]
        assert parsed.queries == ["what is it"]

    def test_punctuation_around_a_link_is_not_part_of_it(self):
        parsed = parse_request("(https://www.loom.com/share/x). What is said?")
        assert parsed.attachment_refs == ["https://www.loom.com/share/x"]
        assert parsed.queries == ["What is said?"]

    def test_only_a_question_is_a_question(self):
        parsed = parse_request("what is the plan")
        assert (parsed.task_refs, parsed.attachment_refs) == ([], [])
        assert parsed.queries == ["what is the plan"]


class TestQuestionLists:
    def test_a_bracketed_list_is_one_question_per_item(self):
        parsed = parse_request(f'{TASK_URL} ["what is the Q3 total", "which segments were created", "who signed off"]')
        assert parsed.task_refs == ["868j1zcc7"]
        assert parsed.queries == ["what is the Q3 total", "which segments were created", "who signed off"]

    def test_single_quotes_smart_quotes_and_bare_items_all_work(self):
        assert parse_request("868j1zcc7 ['a question', 'another']").queries == ["a question", "another"]
        assert parse_request("868j1zcc7 [\u201ca question\u201d, \u201canother\u201d]").queries == ["a question", "another"]
        assert parse_request("868j1zcc7 [what is the plan, when is go-live]").queries == ["what is the plan", "when is go-live"]

    def test_a_quoted_item_keeps_its_commas_and_its_links(self):
        parsed = parse_request('868j1zcc7 ["totals, by month", "what does https://docs.google.com/spreadsheets/d/abc say"]')
        assert parsed.queries == ["totals, by month", "what does https://docs.google.com/spreadsheets/d/abc say"]
        assert parsed.attachment_refs == [], "a link inside a question is part of the question"

    def test_numbering_inside_items_is_dropped(self):
        assert parse_request('868j1zcc7 ["1. first", "2) second"]').queries == ["first", "second"]

    def test_the_list_may_span_lines(self):
        parsed = parse_request(f'{TASK_URL}\n[\n  "first",\n  "second"\n]')
        assert parsed.task_refs == ["868j1zcc7"] and parsed.queries == ["first", "second"]

    def test_words_outside_the_list_are_refused_not_guessed(self):
        parsed = parse_request('868j1zcc7 questions: ["a", "b"]')
        assert parsed.stray == "questions:"
        with pytest.raises(AttachmentRequestError, match="put every question inside the list"):
            resolve('868j1zcc7 questions: ["a", "b"]', store=FakeStore([ref()], [T1]))

    def test_an_empty_list_is_no_question(self):
        with pytest.raises(AttachmentRequestError, match="Ask something"):
            resolve("868j1zcc7 []", store=FakeStore([ref()], [T1]))

    def test_resolution_carries_every_question(self):
        resolved = resolve('868j1zcc7 ["a", "b"]', store=FakeStore([ref(rid="x")], [T1]))
        assert resolved.queries == ["a", "b"] and resolved.query == "a / b"


class FakeStore:
    def __init__(self, references=(), tasks=()):
        self.references = list(references)
        self.tasks = {facts.task_id: facts for facts in tasks}

    def known_task(self, task_id):
        return self.tasks.get(task_id)

    def references_for_task(self, task_id):
        return [r for r in self.references if r.task_id == task_id and r.removed_at is None]

    def find_reference(self, token):
        token_l = token.lower().rstrip("/")
        hits = [
            r for r in self.references
            if r.reference_id == token or r.url.lower() == token_l
            or (token_l.startswith("http") and token_l.startswith(r.url.lower()))
            or r.reference_id.lower().startswith(token_l.split(".")[0])
        ]
        return sorted(hits, key=lambda r: r.removed_at is not None)

    def all_references(self):
        return [r for r in self.references if r.removed_at is None]


T1 = TaskFacts(task_id="868j1zcc7", task_url=TASK_URL, task_name="Reports")
T2 = TaskFacts(task_id="868gwk459", task_url="https://app.clickup.com/t/868gwk459", task_name="Segments")


class TestRules:
    """The six rules, as ruled."""

    def test_a_question_is_required(self):
        with pytest.raises(AttachmentRequestError, match="Ask something"):
            resolve(f"{TASK_URL}", store=FakeStore())

    def test_task_only_opens_everything_on_that_task(self):
        store = FakeStore([ref(rid="a"), ref(rid="b", url="https://www.loom.com/share/x", provider="loom"),
                           ref(task="868gwk459", rid="c", url="https://x.y/z", provider="web")], [T1, T2])
        resolved = resolve("868j1zcc7 what is the total", store=store)
        assert [r.reference_id for r in resolved.references] == ["a", "b"]
        assert resolved.query == "what is the total"

    def test_attachment_only_opens_that_one(self):
        store = FakeStore([ref(rid="a"), ref(rid="b", url="https://x.y/z", provider="web")], [T1])
        resolved = resolve("https://docs.google.com/spreadsheets/d/abc what is the total", store=store)
        assert [r.reference_id for r in resolved.references] == ["a"]

    def test_both_given_the_attachment_must_be_on_the_task(self):
        store = FakeStore([ref(rid="a"), ref(task="868gwk459", rid="c", url="https://x.y/z", provider="web")], [T1, T2])
        resolved = resolve("868j1zcc7 https://docs.google.com/spreadsheets/d/abc total?", store=store)
        assert [r.reference_id for r in resolved.references] == ["a"]

        with pytest.raises(AttachmentRequestError, match="is on task 868gwk459, not on 868j1zcc7"):
            resolve("868j1zcc7 https://x.y/z total?", store=store)

    def test_an_unknown_attachment_on_a_known_task_lists_what_the_task_has(self):
        store = FakeStore([ref(rid="a", title="Budget"), ref(rid="b", url="https://www.loom.com/share/x", provider="loom", title="Loom recording")], [T1])
        with pytest.raises(AttachmentRequestError, match="That task has: Budget; Loom recording"):
            resolve("868j1zcc7 https://nobody.knows/this total?", store=store)

    def test_neither_given_opens_everything(self):
        store = FakeStore([ref(rid="a"), ref(task="868gwk459", rid="c", url="https://x.y/z", provider="web")])
        resolved = resolve("what is the total", store=store)
        assert {r.reference_id for r in resolved.references} == {"a", "c"}

    def test_an_unknown_link_is_refused_never_fetched(self):
        with pytest.raises(AttachmentRequestError, match="no record of https://evil.example/x"):
            resolve("https://evil.example/x what is it", store=FakeStore([ref()]))

    def test_a_removed_attachment_says_when_it_went(self):
        gone = ref(rid="a", removed=datetime(2026, 9, 3, tzinfo=timezone.utc))
        with pytest.raises(AttachmentRequestError, match="removed from task 868j1zcc7 on 2026-09-03"):
            resolve("https://docs.google.com/spreadsheets/d/abc total?", store=FakeStore([gone], [T1]))

    def test_the_same_file_on_two_tasks_is_opened_once(self):
        store = FakeStore([ref(task="868j1zcc7", rid="a"), ref(task="868gwk459", rid="b")])
        resolved = resolve("https://docs.google.com/spreadsheets/d/abc total?", store=store)
        assert len(resolved.references) == 1

    def test_one_task_at_a_time(self):
        with pytest.raises(AttachmentRequestError, match="One task at a time"):
            resolve("868j1zcc7 868gwk459 what", store=FakeStore([ref()], [T1, T2]))

    def test_a_task_with_nothing_on_record_says_so(self):
        with pytest.raises(AttachmentRequestError, match="no attachments or links on record"):
            resolve("868j1zcc7 what", store=FakeStore([], [T1]))

    def test_an_empty_table_says_so(self):
        with pytest.raises(AttachmentRequestError, match="no attachments on record yet"):
            resolve("what", store=FakeStore())


class TestLiveVerification:
    def test_an_unknown_task_without_a_client_is_refused(self):
        with pytest.raises(AttachmentRequestError, match="no ClickUp token"):
            resolve("868j1zcc7 what", store=FakeStore())

    def test_a_task_clickup_cannot_see_is_refused(self):
        def refresh(task_id):
            raise TaskNotFound(task_id)

        with pytest.raises(AttachmentRequestError, match="not a task this workspace can see"):
            resolve("868j1zcc7 what", store=FakeStore(), refresh=refresh)

    def test_a_task_outside_scope_is_refused(self):
        def refresh(task_id):
            raise TaskOutOfScope("Billing")

        with pytest.raises(AttachmentRequestError, match="does not read \\(Billing\\)"):
            resolve("868j1zcc7 what", store=FakeStore([ref()], [T1]), refresh=refresh)

    def test_a_live_read_refreshes_before_opening(self):
        store = FakeStore([ref(rid="a")], [T1])
        seen = []

        def refresh(task_id):
            seen.append(task_id)
            return T1

        resolve("868j1zcc7 what", store=store, refresh=refresh)
        assert seen == ["868j1zcc7"]

    def test_an_outage_falls_back_to_the_table(self):
        def refresh(task_id):
            raise RuntimeError("ClickUp down")

        resolved = resolve("868j1zcc7 what", store=FakeStore([ref(rid="a")], [T1]), refresh=refresh)
        assert [r.reference_id for r in resolved.references] == ["a"]

    def test_an_outage_with_no_record_is_refused(self):
        def refresh(task_id):
            raise RuntimeError("ClickUp down")

        with pytest.raises(AttachmentRequestError, match="unreachable"):
            resolve("868j1zcc7 what", store=FakeStore(), refresh=refresh)


class TestPastedLinks:
    """What people paste is not always the bare link."""

    def test_a_markdown_link_is_its_link_not_the_question_list(self):
        """It was swallowed into the list, and with no reference left the
        command opened every reference in the Vault instead of one sheet."""
        text = '[Q3 tracker](https://docs.google.com/spreadsheets/d/1AbC) ["what is the Q3 total"]'
        parsed = parse_request(text)
        assert parsed.attachment_refs == ["https://docs.google.com/spreadsheets/d/1AbC"]
        assert parsed.queries == ["what is the Q3 total"] and parsed.stray == ""

        everything = FakeStore([ref(rid="a"), ref(task="868gwk459", rid="c", url="https://x.y/z", provider="web")])
        with pytest.raises(AttachmentRequestError, match="no record of https://docs.google.com/spreadsheets/d/1AbC"):
            resolve(text, store=everything)

    def test_a_markdown_task_link_names_the_task(self):
        parsed = parse_request(f'[the task]({TASK_URL}) ["q"]')
        assert parsed.task_refs == ["868j1zcc7"] and parsed.attachment_refs == []

    @pytest.mark.parametrize("link", [
        f"{TASK_URL}?comment=90120123456",
        f"{TASK_URL}#comment",
        f"task:{TASK_URL}?comment=90120123456",
    ])
    def test_a_task_link_with_what_clickup_appends_is_still_the_task(self, link):
        """ClickUp's "copy link to comment" was taken for a file to open."""
        parsed = parse_request(f'{link} ["who signed off"]')
        assert parsed.task_refs == ["868j1zcc7"] and parsed.attachment_refs == []

    def test_a_team_scoped_link_to_a_comment_names_its_task(self):
        assert parse_request("https://app.clickup.com/t/36010450/PROJ-12?comment=5 q").task_refs == ["PROJ-12"]

    def test_a_link_to_one_file_on_a_task_stays_that_file(self):
        """The table's own address for a file ClickUp sent no download link
        for. Pasted back, it opens that file, not everything on the task."""
        link = f"{TASK_URL}?attachment={UUID}.docx"
        parsed = parse_request(f"{link} what is it")
        assert parsed.attachment_refs == [link] and parsed.task_refs == []


class TestCustomTaskIds:
    """A workspace's own ids (PROJ-12) cannot be looked up on this route."""

    def test_a_word_shaped_like_one_stays_in_the_question(self):
        """The shape is also "GPT-4", which was cut out of the question."""
        parsed = parse_request("what did the GPT-4 rollout cost")
        assert parsed.task_refs == []
        assert parsed.queries == ["what did the GPT-4 rollout cost"]

    @pytest.mark.parametrize("text", [
        "task:PROJ-12 status",
        "https://app.clickup.com/t/36010450/PROJ-12 status",
    ])
    def test_one_is_refused_with_the_reason_rather_than_looked_up(self, text):
        """The live read called it missing and the table never knew it."""
        called = []

        def refresh(task_id):
            called.append(task_id)
            raise TaskNotFound(task_id)

        for kwargs in ({"refresh": refresh}, {}):
            with pytest.raises(AttachmentRequestError, match="PROJ-12 is a custom task id"):
                resolve(text, store=FakeStore([ref()], [T1]), **kwargs)
        assert called == []
