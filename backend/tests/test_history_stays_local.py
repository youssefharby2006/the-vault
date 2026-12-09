"""Turns from ClickUp never reach the planner as history.

The planner is a Claude call. `/clickup`, `/comments` and `/attachment` keep
everything on this machine, and that has to include the transcript: the answer
to a `/clickup` question is written from ClickUp work, and the next plain
question in the same conversation would otherwise hand it to Claude as context.

No database here; the store is stubbed so that what the service writes and
what it asks for can be seen directly. The same rule against a real PostgreSQL
is in test_conversations_api.py and test_ask_persistence.py.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conversations import service, store
from conversations.model import Message
from orchestration.commands import LOCAL_SOURCES, PLANNER_SOURCES

EVERY_SOURCE = sorted(LOCAL_SOURCES | PLANNER_SOURCES)


def _message(**overrides) -> Message:
    fields = {
        "id": 1,
        "role": "user",
        "content": "q",
        "turn_index": 0,
        "created_at": datetime.now(timezone.utc),
    }
    fields.update(overrides)
    return Message(**fields)


@pytest.fixture
def appended(monkeypatch):
    """Every row the service tried to write, as the store would have seen it."""
    rows: list[dict] = []

    def fake_append(conversation_id, **fields):
        rows.append({"conversation_id": conversation_id, **fields})
        return _message(role=fields["role"], content=fields["content"])

    monkeypatch.setattr(store, "append", fake_append)
    return rows


class TestTurnsCarryTheirSource:
    @pytest.mark.parametrize("source", EVERY_SOURCE)
    def test_the_question_is_stored_with_it(self, appended, source):
        service.record_question("c1", question="anything", source=source)
        assert appended[-1]["metadata"]["source"] == source

    @pytest.mark.parametrize("source", EVERY_SOURCE)
    def test_the_answer_is_stored_with_it(self, appended, source):
        service.record_answer("c1", answer="something", source=source)
        assert appended[-1]["metadata"]["source"] == source

    def test_a_turn_with_no_source_is_stored_without_one(self, appended):
        """Not defaulted to the corpus. A caller that does not say where a turn
        came from is recording one the planner will never see."""
        service.record_question("c1", question="anything")
        service.record_answer("c1", answer="something")
        assert all("source" not in row["metadata"] for row in appended)

    def test_the_source_sits_beside_the_other_metadata(self, appended):
        service.record_question(
            "c1",
            question="q",
            attachment={"name": "brief.pdf", "size": 3},
            source="documents",
        )
        service.record_answer(
            "c1", answer="a", sources=[{"id": 1}], error="RuntimeError", source="documents"
        )

        assert appended[0]["metadata"] == {
            "attachment": {"name": "brief.pdf", "size": 3},
            "source": "documents",
        }
        assert appended[1]["metadata"] == {
            "sources": [{"id": 1}],
            "error": "RuntimeError",
            "source": "documents",
        }


class TestWhatThePlannerIsGiven:
    def test_history_asks_the_store_for_planner_sources_only(self, monkeypatch):
        asked: dict = {}

        def fake_recent_turns(conversation_id, *, user_id, limit, sources=None):
            asked.update(
                conversation_id=conversation_id,
                user_id=user_id,
                limit=limit,
                sources=sources,
            )
            return [_message(content="What are workflows")]

        monkeypatch.setattr(store, "recent_turns", fake_recent_turns)

        history = service.history_for_prompt("c1", user_id="u1")

        assert asked == {
            "conversation_id": "c1",
            # Passed down rather than assumed: this list goes into a prompt.
            "user_id": "u1",
            "limit": service.HISTORY_TURNS,
            "sources": PLANNER_SOURCES,
        }
        assert history == [{"role": "user", "content": "What are workflows"}]

    def test_no_local_source_is_ever_asked_for(self):
        assert PLANNER_SOURCES
        assert not (PLANNER_SOURCES & LOCAL_SOURCES)
