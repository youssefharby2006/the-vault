"""The command path's shared pieces: the question list, the log line, the footer."""

from __future__ import annotations

import json

from LLM.model import Evidence
from orchestration.nodes.answer_from_attachments import _footer
from orchestration.state import queries_of
from orchestration.state_logging import _summarize_state


def test_the_questions_fall_back_to_the_one_question():
    assert queries_of({"question": "q", "queries": ["", "  "]}) == ["q"]
    assert queries_of({"question": "q", "queries": ["a", "b"]}) == ["a", "b"]
    assert queries_of({"question": "q"}) == ["q"]


def test_a_partly_unreadable_file_is_named_in_the_answer():
    """Found nothing is never claimed about text the reader could not see."""
    text = _footer([], [], [{
        "label": "plan.xlsx", "url": "https://x/plan.xlsx",
        "question": 2, "unread": 1, "windows": 4,
    }])
    assert "Read with gaps:" in text
    assert "1 of 4" in text and "question 2" in text


def test_a_clickup_question_is_logged_by_size_only():
    """The question and the task titles name the client (FR-30)."""
    state = {
        "source": "clickup",
        "question": "what did Contoso agree",
        # LocalSearchNode always sets this, word for word.
        "planned_queries": ["what did Contoso agree"],
        "evidence": [Evidence(
            source="internal", title="Contoso audit",
            url="https://app.clickup.com/t/868j1zcc7", text="abc",
        )],
        "sources": [{"title": "Contoso audit", "url": "https://app.clickup.com/t/868j1zcc7"}],
    }
    summary = _summarize_state(state)
    assert "Contoso" not in json.dumps(summary, default=str)
    assert summary["question_chars"] == len(state["question"])
    assert summary["source_count"] == 1
    assert summary["planned_query_count"] == 1


def test_a_corpus_question_is_still_logged_in_full():
    summary = _summarize_state({"source": "documents", "question": "how do workflows run"})
    assert summary["question"] == "how do workflows run"
