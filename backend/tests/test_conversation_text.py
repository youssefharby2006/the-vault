"""The conversation text that is made rather than stored.

Two pieces: the title a new conversation gets from the planner's reading of its
first question, and the line of a turn shown under a search result. Both are
pure functions, so nothing here needs a database; the search query itself is
covered with the store replaced, and against PostgreSQL in
test_ask_persistence.py.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conversations import service, store
from conversations.service import (
    search_conversations,
    snippet_around,
    title_from_question,
)

LONG_QUESTION = (
    "How should a consultant configure the HubSpot deal pipeline stages for a "
    "company with three regional sales teams"
)


class TestTitleFromQuestion:
    def test_a_short_question_is_the_title_without_its_question_mark(self):
        assert (
            title_from_question("how do workflows enroll contacts?")
            == "How do workflows enroll contacts"
        )

    def test_the_first_sentence_wins_when_it_fits(self):
        assert (
            title_from_question(
                "Set up lead scoring. Then explain the MQL thresholds in detail."
            )
            == "Set up lead scoring"
        )

    def test_a_long_question_is_cut_on_a_word(self):
        title = title_from_question(LONG_QUESTION)

        assert title is not None
        assert title.endswith("…")
        assert len(title) <= service.TITLE_FROM_QUESTION_LENGTH + 1
        assert LONG_QUESTION.startswith(title[:-1])
        # Cut at a word boundary, so the next character was a space.
        assert LONG_QUESTION[len(title) - 1] == " "

    def test_whitespace_and_control_characters_are_flattened(self):
        assert title_from_question("What is\n\ta  workflow") == "What is a workflow"

    @pytest.mark.parametrize("empty", ["   ", "???", None, 42])
    def test_nothing_to_make_a_title_from(self, empty):
        assert title_from_question(empty) is None


class TestRetitle:
    def test_writes_the_title_for_its_owner(self, monkeypatch):
        written = {}

        def fake_set_title(conversation_id, user_id, title):
            written["args"] = (conversation_id, user_id, title)
            return True

        monkeypatch.setattr(store, "set_title", fake_set_title)

        title = service.retitle_from_plan("c1", "u1", "what is a workflow?")

        assert title == "What is a workflow"
        assert written["args"] == ("c1", "u1", "What is a workflow")

    def test_writes_nothing_when_the_plan_has_no_question(self, monkeypatch):
        monkeypatch.setattr(
            store, "set_title", lambda *args: pytest.fail("wrote a title")
        )

        assert service.retitle_from_plan("c1", "u1", "") is None

    def test_reports_nothing_written_when_the_row_is_not_theirs(self, monkeypatch):
        monkeypatch.setattr(store, "set_title", lambda *args: False)

        assert service.retitle_from_plan("c1", "u1", "What is a workflow") is None


class TestSnippet:
    def test_the_match_is_inside_the_snippet(self):
        text = "word " * 40 + "Northwind renewal is due in March. " + "more " * 40

        snippet = snippet_around(text, "northwind")

        assert snippet is not None
        assert "Northwind renewal" in snippet
        assert snippet.startswith("…") and snippet.endswith("…")

    def test_a_short_turn_is_shown_whole(self):
        assert (
            snippet_around("The renewal is due in March.", "renewal")
            == "The renewal is due in March."
        )

    def test_no_match_or_no_text_is_none(self):
        assert snippet_around("Nothing here", "renewal") is None
        assert snippet_around(None, "renewal") is None


class TestSearch:
    def test_one_letter_answers_nothing_without_asking_the_database(
        self, monkeypatch
    ):
        monkeypatch.setattr(store, "search", lambda *args, **kwargs: pytest.fail("queried"))

        assert search_conversations("u1", "a") == []
        assert search_conversations("u1", None) == []

    def test_hits_carry_a_snippet_from_the_matching_turn(self, monkeypatch):
        seen = {}

        def fake_search(user_id, text, **_kwargs):
            seen["args"] = (user_id, text)
            return [
                {
                    "id": "c1",
                    "title": "Renewals",
                    "updated_at": datetime(2026, 9, 15, tzinfo=timezone.utc),
                    "match": "The renewal is due in March.",
                }
            ]

        monkeypatch.setattr(store, "search", fake_search)

        [hit] = search_conversations("u1", "  renewal  ")

        assert seen["args"] == ("u1", "renewal")
        assert hit.public() == {
            "id": "c1",
            "title": "Renewals",
            "updatedAt": "2026-09-15T00:00:00+00:00",
            "snippet": "The renewal is due in March.",
        }

    def test_a_title_only_match_has_no_snippet(self, monkeypatch):
        monkeypatch.setattr(
            store,
            "search",
            lambda *args, **kwargs: [
                {
                    "id": "c1",
                    "title": "Renewals",
                    "updated_at": datetime(2026, 9, 15, tzinfo=timezone.utc),
                    "match": None,
                }
            ],
        )

        [hit] = search_conversations("u1", "renewals")

        assert hit.snippet is None


class TestLikePattern:
    def test_wildcards_are_taken_literally(self):
        assert store._like_pattern("50%_off") == "%50\\%\\_off%"

    def test_a_backslash_is_escaped_first(self):
        assert store._like_pattern("a\\b") == "%a\\\\b%"
