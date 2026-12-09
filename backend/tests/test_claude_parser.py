"""The JSON Claude writes back, in the shapes it actually comes in.

The prompts ask for a bare object. The model mostly obliges; when it wraps
the object in a code fence or a sentence, or prints nothing, the parser has
to say what it found rather than fail the question.
"""

import pytest

from claude.parser import ClaudeParser, json_object_text

PARSER = ClaudeParser()
REVIEW = '{"evidence": [{"url": "https://x", "title": "T", "relevant_evidence": "E"}]}'


def test_bare_object_is_unchanged():
    assert json_object_text(REVIEW) == REVIEW


def test_fenced_object_is_unwrapped_with_or_without_a_language_tag():
    assert json_object_text(f"```json\n{REVIEW}\n```") == REVIEW
    assert json_object_text(f"```\n{REVIEW}\n```\n") == REVIEW


def test_object_inside_prose_is_found():
    text = f"Here is the review you asked for:\n\n{REVIEW}\n\nLet me know if you need more."
    assert json_object_text(text) == REVIEW


def test_external_review_reads_a_fenced_reply():
    reviewed = PARSER.parse_external_review(f"Sure!\n```json\n{REVIEW}\n```")
    assert [(r.url, r.title, r.relevant_evidence) for r in reviewed] == [("https://x", "T", "E")]


def test_empty_reply_is_a_value_error_that_says_so():
    for text in ("", "   \n"):
        with pytest.raises(ValueError, match="empty response"):
            PARSER.parse_external_review(text)


def test_prose_without_an_object_is_a_value_error_not_a_decode_error():
    with pytest.raises(ValueError, match="invalid JSON"):
        PARSER.parse_external_review("I could not find anything relevant.")


def test_a_list_is_not_an_object():
    with pytest.raises(ValueError, match="JSON object"):
        PARSER.parse_json("[1, 2]")


def test_plan_and_evaluation_read_fenced_replies_too():
    plan = PARSER.parse_plan('```json\n{"contextualized_question": "q", "queries": ["a"]}\n```')
    assert plan.queries == ["a"]
    evaluation = PARSER.parse_evaluation(
        'Result:\n{"usable_chunk_indices": [0], "missing_information": []}', query="q", chunk_count=1,
    )
    assert evaluation.usable_chunk_indices == [0]
