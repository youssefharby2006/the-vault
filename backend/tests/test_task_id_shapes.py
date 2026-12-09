"""What counts as a ClickUp task id, decided once and read by every command.

Found in an edge-case sweep: "/clickup why is the timeout 30000ms?" took
"30000ms" for a task, cut it out of the question ("why is the timeout") and
narrowed retrieval to a task that did not exist. The refusal check for ids
inside a question read the same pattern and refused the question outright.
"""

from __future__ import annotations

import pytest

from attachments.request import BARE_TASK_ID_RE
from orchestration.local_request import parse_local_request
from orchestration.nodes.divide_questions import reference_in

REAL_IDS = ["868j1zcc7", "86caxqxvv", "123nktjqpru", "86cb02awd", "86cb01xz6", "86caugybd", "123nktjr13x"]
ORDINARY = ["30000ms", "20260913a", "2fa12345", "1080p", "3rdparty", "2026", "10000000"]


@pytest.mark.parametrize("token", REAL_IDS)
def test_real_ids_still_count(token):
    assert BARE_TASK_ID_RE.match(token)


@pytest.mark.parametrize("token", ORDINARY)
def test_ordinary_words_do_not(token):
    assert not BARE_TASK_ID_RE.match(token)


@pytest.mark.parametrize("question", [
    "why is the timeout 30000ms?",
    "what changed in release 20260913a?",
    "what does the 2fa12345 code do?",
])
def test_a_command_keeps_the_whole_question_and_names_no_task(question):
    request = parse_local_request(question, source="clickup")
    assert request.task_id is None
    assert request.queries == [question]


def test_a_real_id_is_still_taken_as_the_task():
    request = parse_local_request("868j1zcc7 what did the report recommend", source="clickup")
    assert request.task_id == "868j1zcc7"
    assert request.queries == ["what did the report recommend"]


@pytest.mark.parametrize("question", [
    "why is the timeout 30000ms?",
    "what changed in release 20260913a?",
    "how did COVID-19 change the rota?",
])
def test_the_refusal_check_does_not_refuse_them_either(question):
    assert reference_in(question) is None


def test_the_refusal_check_still_catches_a_real_id():
    assert reference_in("what is on 86caxqxvv") == "86caxqxvv"
