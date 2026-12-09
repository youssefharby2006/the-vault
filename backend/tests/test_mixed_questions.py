"""A message can mix questions that can be answered with ones that cannot.

Each is judged on its own. A link or id inside a question is refused with a
sentence saying where it belongs, deterministically, before the planner. What
the data does not hold, or what The Vault may not do, is the writer's call,
under rules only the commands get. The good questions are answered either way.
"""

from __future__ import annotations

import asyncio

import json

from claude.model import ClaudeResponse
from generation.prompt_builder import build_prompt_using_evidence, evidence_system_message
from LLM.model import Evidence
from orchestration.nodes.answer_from_attachments import AnswerFromAttachmentsNode
from orchestration.nodes.divide_questions import DivideQuestionsNode, reference_in
from orchestration.nodes.local_answer import LocalAnswerNode
from orchestration.nodes.local_search import LocalSearchNode
from retrieve.model import RetrievedChunk
from tools.vault_search import VaultSearch

LINKED = "what does https://docs.google.com/document/d/abc say"


class FakePlanner:
    """The splitter's client: answers with a fixed list of questions."""

    def __init__(self, queries):
        self.queries = list(queries)
        self.calls = []

    async def run(self, request):
        self.calls.append(request.prompt)
        return ClaudeResponse(text=json.dumps({"questions": self.queries}))


def divide(queries, planner=None, source="clickup"):
    state = {"question": " / ".join(queries), "queries": queries, "source": source}
    return asyncio.run(DivideQuestionsNode(planner).run(state))


class TestWhatCountsAsAReference:
    def test_links_and_clickup_ids_inside_a_question(self):
        assert reference_in(LINKED) == "https://docs.google.com/document/d/abc"
        assert reference_in("what is on 86caxqxvv") == "86caxqxvv"
        assert reference_in("summarize da26a706-5cf9-44dc-8ea1-66eae8fd878a.md") == (
            "da26a706-5cf9-44dc-8ea1-66eae8fd878a.md"
        )

    def test_ordinary_words_are_not_references(self):
        for question in ("how did COVID-19 change the rota", "is GPT-4 used here",
                         "which 3rdparty tools", "what happened in 2026", "who owns ISO-9001"):
            assert reference_in(question) is None, question


class TestRefusingOneQuestion:
    def test_the_bad_question_is_refused_and_the_good_one_kept(self):
        out = divide(["what was the outcome", LINKED])
        assert out["queries"] == ["what was the outcome", LINKED]
        reason = out["refusals"][LINKED]
        assert "inside the question" in reason and "before the question list" in reason
        assert "/clickup" in reason, "the example is the command's own"

    def test_attachment_refusals_show_the_attachment_example(self):
        out = divide([LINKED], source="attachments")
        assert "/attachment" in out["refusals"][LINKED]

    def test_only_the_good_questions_reach_the_planner(self):
        planner = FakePlanner(["outcome", "errors"])
        out = divide(["what was the outcome and how many errors", "see 86caxqxvv"], planner)
        assert len(planner.calls) == 1
        assert "what was the outcome and how many errors" in planner.calls[0]
        assert "86caxqxvv" not in planner.calls[0], "a refused question is never sent"
        assert out["queries"] == ["outcome", "errors", "see 86caxqxvv"]
        assert list(out["refusals"]) == ["see 86caxqxvv"]

    def test_refusals_run_without_a_planner_too(self):
        out = divide(["fine", LINKED], planner=None)
        assert LINKED in out["refusals"]

    def test_nothing_to_refuse_and_no_planner_changes_nothing(self):
        assert divide(["fine", "also fine"], planner=None) == {}

    def test_every_question_refused_still_answers_each(self):
        out = divide([LINKED, "see 86caxqxvv"])
        assert out["queries"] == [LINKED, "see 86caxqxvv"] and len(out["refusals"]) == 2


class Retriever:
    def __init__(self):
        self.calls = []

    def retrieve(self, query, top_k=5, *, source_prefix=None):
        self.calls.append(query)
        return [RetrievedChunk(id=query, text=f"about {query}", source="https://app.clickup.com/t/t1", score=1.0)]

    def close(self):
        pass


class Writer:
    def __init__(self):
        self.seen = []
        self.rules = []

    def stream_answer(self, question, evidence, history=None, *, first_marker=1,
                      markers=None, max_tokens=None, extra_rules=None):
        self.seen.append(question)
        self.rules.append(extra_rules)
        yield f"answer to {question}"


class TestTheRestOfThePath:
    def state(self):
        return {
            "source": "clickup", "question": "x",
            "queries": ["what was the outcome", LINKED],
            "refusals": {LINKED: "refused: link inside"},
        }

    def test_nothing_is_retrieved_for_a_refused_question(self):
        retriever = Retriever()
        search = VaultSearch(Retriever(), clickup_retriever=retriever)
        out = asyncio.run(LocalSearchNode(search).run(self.state()))
        assert retriever.calls == ["what was the outcome"]
        assert out["evidence_by_query"][1] == []

    def test_the_refused_question_gets_its_reason_and_the_other_an_answer(self):
        writer = Writer()
        state = {**self.state(), "evidence_by_query": [
            [Evidence(source="internal", title="t", url="u", text="the outcome")], []]}
        out = LocalAnswerNode(writer).run(state)
        assert writer.seen == ["what was the outcome"]
        assert "answer to what was the outcome" in out["final_answer"]
        assert "refused: link inside" in out["final_answer"]


class TestTheWritersRules:
    def test_the_commands_get_rules_naming_where_they_read(self):
        writer = Writer()
        state = {"source": "comments", "task_id": "t1", "queries": ["q"], "question": "q",
                 "evidence_by_query": [[Evidence(source="internal", title="t", url="u", text="x")]]}
        LocalAnswerNode(writer).run(state)
        assert "this task's comments" in writer.rules[0]
        assert "cannot do that" in writer.rules[0]

    def test_attachments_name_the_files(self):
        node = AnswerFromAttachmentsNode(None)
        assert "the files that were opened" in node.rules_for({})

    def test_a_question_with_no_evidence_is_told_it_is_not_there(self):
        node = LocalAnswerNode(None)
        assert node.empty_answer({"source": "clickup"}, 0) == "This isn't in the ClickUp tasks."

    def test_a_plain_questions_prompt_is_unchanged(self):
        prompt = build_prompt_using_evidence("q", [])
        assert prompt[0].content == evidence_system_message.strip()

    def test_extra_rules_are_added_to_the_shared_ones(self):
        prompt = build_prompt_using_evidence("q", [], extra_rules="Only ClickUp.")
        assert prompt[0].content.startswith(evidence_system_message.strip())
        assert prompt[0].content.endswith("Only ClickUp.")
