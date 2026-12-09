"""Every command splits what was typed into the person's own questions.

One small Claude call, word for word, with everything typed; these hold it to
sending the question alone, to falling back to what was typed, and to running
before `/clickup`, `/comments` and `/attachment` read anything.
"""

from __future__ import annotations

import asyncio
import json

from claude.model import ClaudeResponse
from orchestration.graph import build_graph
from orchestration.nodes.divide_questions import DivideQuestionsNode, parse_questions
from retrieve.model import RetrievedChunk
from tools.vault_search import VaultSearch


class FakeClient:
    def __init__(self, questions=(), error=None, success=True):
        self.questions = list(questions)
        self.error = error
        self.success = success
        self.prompts = []

    async def run(self, request):
        self.prompts.append(request.prompt)
        if self.error:
            raise self.error
        return ClaudeResponse(text=json.dumps({"questions": self.questions}), success=self.success)


def divide(client, message="x", queries=None):
    state = {"question": message}
    if queries is not None:
        state["queries"] = queries
    return asyncio.run(DivideQuestionsNode(client).run(state)).get("queries")


class ClientNames:
    """Stands in for the GLiNER encoder: every name it is given is a client."""

    def __init__(self, *names, broken=False):
        self.names, self.broken = names, broken

    def detect(self, text):
        from sanitize.model import Entity, SanitizationFailure

        if self.broken:
            raise SanitizationFailure(reason="the NER detector could not load")
        return [Entity(text=n, kind="client", source="ner") for n in self.names if n in text]


class TestSanitizedSplit:
    def test_claude_gets_placeholders_and_the_questions_get_the_names_back(self):
        client = FakeClient(["what did [[CLIENT_1]] ask for?", "when is [[CLIENT_1]] due?"])
        node = DivideQuestionsNode(client, detector=ClientNames("Acme Dental"))

        queries = asyncio.run(node.run(
            {"question": "what did Acme Dental ask for and when is it due?"}
        ))["queries"]

        assert "Acme Dental" not in client.prompts[0]
        assert "[[CLIENT_1]]" in client.prompts[0]
        assert queries == ["what did Acme Dental ask for?", "when is Acme Dental due?"]

    def test_a_question_the_gate_cannot_clean_is_not_sent(self):
        client = FakeClient(["never used"])
        node = DivideQuestionsNode(client, detector=ClientNames(broken=True))

        queries = asyncio.run(node.run({"question": "what did Acme Dental ask for?"}))["queries"]

        assert client.prompts == []
        assert queries == ["what did Acme Dental ask for?"]


class TestSplitting:
    def test_a_message_with_several_questions_becomes_several(self):
        assert divide(FakeClient(["what was built?", "who built it?"]),
                      "what was built and who built it?") == ["what was built?", "who built it?"]

    def test_only_the_question_is_sent(self):
        client = FakeClient(["a"])
        divide(client, "what and why?")
        assert "what and why?" in client.prompts[0]

    def test_a_typed_list_goes_whole_in_one_call(self):
        client = FakeClient(["a", "b", "c"])
        assert divide(client, queries=["a and b", "c"]) == ["a", "b", "c"]
        assert len(client.prompts) == 1 and "1. a and b\n2. c" in client.prompts[0]

    def test_a_request_to_act_comes_back_as_typed(self):
        """The planner rewrote this into a status search; the splitter must not."""
        client = FakeClient(["what did Omar say?", "mark that task as done"])
        out = divide(client, queries=["what did Omar say?", "mark that task as done"])
        assert out == ["what did Omar say?", "mark that task as done"]

    def test_the_prompt_makes_every_question_carry_its_subject(self):
        """Found live: "how many workflows were rebuilt?" lost "Fabrikam", and
        the writer answered for every migration it could find."""
        from orchestration.nodes.divide_questions import SPLIT_PROMPT

        assert "make sense on its own" in SPLIT_PROMPT
        assert "how many workflows were rebuilt in the Fabrikam migration?" in SPLIT_PROMPT

    def test_the_client_carries_over_even_past_a_noun_of_its_own(self):
        """Found live: "how many records were cleaned in the Sales Hub?" kept
        its hub and lost "Contoso", because it already named something."""
        from orchestration.nodes.divide_questions import SPLIT_PROMPT

        assert "even when the question names something of its" in SPLIT_PROMPT
        assert "how many records were\n  cleaned in the Sales Hub in the Contoso rollout?" in SPLIT_PROMPT

    def test_a_repeat_is_answered_once(self):
        assert divide(FakeClient(["who", "who", "when"]), "x") == ["who", "when"]

    def test_a_failed_call_keeps_what_was_typed(self):
        assert divide(FakeClient(error=RuntimeError("cli missing")), "a and b?") == ["a and b?"]
        assert divide(FakeClient(["x"], success=False), "a and b?") == ["a and b?"]

    def test_an_empty_answer_keeps_what_was_typed(self):
        assert divide(FakeClient([]), queries=["a", "b"]) == ["a", "b"]

    def test_without_a_client_nothing_changes(self):
        assert divide(None, "a and b?") is None


class TestParsing:
    def test_fenced_json_is_read(self):
        assert parse_questions('```json\n{"questions": ["a", "b"]}\n```') == ["a", "b"]

    def test_the_wrong_shape_is_nothing(self):
        assert parse_questions('["a"]') == []
        assert parse_questions("Sure! Here you go") == []
        assert parse_questions("") == []


class FakeRetriever:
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

    def stream_answer(self, *, question, evidence, markers, max_tokens=None, extra_rules=None):
        self.seen.append(question)
        yield f"answer to {question}"


class Never:
    def __getattr__(self, name):
        raise AssertionError(f"the command path must not call {name}")


def graph(client, retriever, writer):
    return build_graph(
        claude_service=Never(),
        vault_search=VaultSearch(FakeRetriever(), clickup_retriever=retriever,
                                 comment_retriever=retriever),
        external_search=Never(),
        generation_service=writer,
        local_generation_service=writer,
        question_split_client=client,
    )


class TestEveryCommand:
    def test_clickup_splits_before_it_retrieves(self):
        retriever, writer = FakeRetriever(), Writer()
        asyncio.run(graph(FakeClient(["what was built", "who built it"]), retriever, writer).ainvoke({
            "question": "what was built and who built it?", "source": "clickup",
            "queries": ["what was built and who built it?"], "evidence": [],
        }))
        assert retriever.calls == ["what was built", "who built it"]
        assert writer.seen == ["what was built", "who built it"]

    def test_comments_splits_too(self):
        retriever, writer = FakeRetriever(), Writer()
        asyncio.run(graph(FakeClient(["a", "b"]), retriever, writer).ainvoke({
            "question": "a and b", "source": "comments", "queries": ["a and b"], "evidence": [],
        }))
        assert retriever.calls == ["a", "b"]

    def test_attachment_splits_before_anything_is_opened(self):
        client = FakeClient(["what is in the sheet", "who owns it"])
        out = asyncio.run(graph(client, FakeRetriever(), Writer()).ainvoke({
            "question": "what is in the sheet and who owns it", "source": "attachments",
            "queries": ["what is in the sheet and who owns it"], "evidence": [],
        }))
        assert out["queries"] == ["what is in the sheet", "who owns it"]

    def test_without_a_client_the_question_is_answered_as_typed(self):
        retriever, writer = FakeRetriever(), Writer()
        asyncio.run(graph(None, retriever, writer).ainvoke({
            "question": "a and b", "source": "clickup", "queries": ["a and b"], "evidence": [],
        }))
        assert retriever.calls == ["a and b"]
