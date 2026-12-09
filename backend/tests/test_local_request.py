"""`/comments` and `/clickup` share `/attachment`'s shape, minus the attachment link."""

from __future__ import annotations

import pytest

from orchestration.local_request import LocalRequestError, parse_local_request


class TestShape:
    def test_a_task_and_a_question(self):
        out = parse_local_request(
            "https://app.clickup.com/t/90152645002/123nktjqevx what was built", source="clickup"
        )
        assert out.task_id == "123nktjqevx" and out.queries == ["what was built"]
        assert out.query == "what was built"

    def test_a_bare_id_a_custom_id_and_a_prefix(self):
        assert parse_local_request("868j1zcc7 status", source="comments").task_id == "868j1zcc7"
        bare = parse_local_request("PROJ-12 status", source="comments")
        assert bare.task_id is None and bare.queries == ["PROJ-12 status"]
        assert parse_local_request("task:PROJ-12 status", source="comments").task_id == "PROJ-12"
        assert parse_local_request("task:whatever status", source="comments").task_id == "whatever"

    def test_a_word_shaped_like_a_custom_id_stays_in_the_question(self):
        """It was taken for the task and cut out of the question."""
        out = parse_local_request("what did the GPT-4 rollout cost", source="clickup")
        assert out.task_id is None and out.queries == ["what did the GPT-4 rollout cost"]

    @pytest.mark.parametrize("source", ["comments", "clickup"])
    def test_a_link_to_a_comment_is_its_task(self, source):
        """It was refused as an attachment link that belongs to /attachment."""
        out = parse_local_request(
            'https://app.clickup.com/t/868j1zcc7?comment=90120123456 ["who signed off"]', source=source
        )
        assert out.task_id == "868j1zcc7" and out.queries == ["who signed off"]

    def test_a_task_given_as_a_markdown_link(self):
        out = parse_local_request('[t](https://app.clickup.com/t/868j1zcc7) ["q"]', source="clickup")
        assert out.task_id == "868j1zcc7" and out.queries == ["q"]

    def test_the_task_may_come_after_the_question(self):
        out = parse_local_request("what was built 868j1zcc7", source="clickup")
        assert out.task_id == "868j1zcc7" and out.queries == ["what was built"]

    def test_without_a_task_the_whole_table_is_meant(self):
        out = parse_local_request("what was built for Growship in 2026", source="clickup")
        assert out.task_id is None and out.queries == ["what was built for Growship in 2026"]

    def test_a_list_is_one_question_per_item(self):
        out = parse_local_request(
            '868j1zcc7 ["what did the client say", "who signed off"]', source="comments"
        )
        assert out.task_id == "868j1zcc7"
        assert out.queries == ["what did the client say", "who signed off"]
        assert out.query == "what did the client say / who signed off"

    def test_a_list_with_no_task_reads_everything(self):
        out = parse_local_request("['a', 'b']", source="clickup")
        assert out.task_id is None and out.queries == ["a", "b"]


class TestRefusals:
    def test_an_attachment_link_belongs_to_the_attachment_command(self):
        with pytest.raises(LocalRequestError, match="/attachment"):
            parse_local_request(
                "https://docs.google.com/spreadsheets/d/abc what is in it", source="clickup"
            )

    def test_one_task_at_a_time(self):
        with pytest.raises(LocalRequestError, match="One task at a time"):
            parse_local_request("868j1zcc7 868j1zcc8 what", source="comments")

    def test_words_outside_the_list_are_refused_not_guessed(self):
        with pytest.raises(LocalRequestError, match="Could not place"):
            parse_local_request('stray ["a"]', source="comments")

    def test_no_question_is_refused_with_the_commands_own_example(self):
        with pytest.raises(LocalRequestError, match=r"Ask something after /comments, for example: /comments"):
            parse_local_request("868j1zcc7", source="comments")
        with pytest.raises(LocalRequestError, match=r"Ask something after /clickup"):
            parse_local_request("", source="clickup")
