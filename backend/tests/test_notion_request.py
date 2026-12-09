"""Naming a Notion page in a command, and which command takes what."""

from __future__ import annotations

import pytest

from orchestration.local_request import LocalRequestError, parse_local_request
from orchestration.nodes.local_answer import where_for
from tools.vault_search import source_prefix_for

HEX = "3d3e594a4130808d941fdd026c2ffb72"
LINK = f"https://www.notion.so/Onboarding-{HEX}"


class TestNamingAPage:
    @pytest.mark.parametrize(
        "ref",
        [LINK, f"https://app.notion.com/p/{HEX}", HEX, f"page:{HEX}", f"task:{HEX}",
         "3d3e594a-4130-808d-941f-dd026c2ffb72", f"({LINK})"],
    )
    def test_every_spelling_narrows_notion_to_the_page(self, ref):
        local = parse_local_request(f"{ref} what is on the checklist", source="notion")
        assert local.task_id == HEX
        assert local.queries == ["what is on the checklist"]

    def test_a_bracketed_list_keeps_links_inside_it_verbatim(self):
        local = parse_local_request(f'{LINK} ["read {LINK}", "second"]', source="notion")
        assert local.task_id == HEX
        assert local.queries == [f"read {LINK}", "second"]

    def test_no_page_reads_every_page(self):
        assert parse_local_request("what do we know", source="notion").task_id is None

    def test_comments_takes_a_task_or_a_page(self):
        assert parse_local_request("868j1zcc7 who signed off", source="comments").task_id == "868j1zcc7"
        assert parse_local_request(f"{LINK} who signed off", source="comments").task_id == HEX


class TestRefusals:
    def test_clickup_refuses_a_page_and_notion_refuses_a_task(self):
        with pytest.raises(LocalRequestError, match="Use /notion"):
            parse_local_request(f"{LINK} what", source="clickup")
        with pytest.raises(LocalRequestError, match="Use /clickup"):
            parse_local_request("868j1zcc7 what", source="notion")

    def test_two_pages_is_one_too_many(self):
        with pytest.raises(LocalRequestError, match="One page at a time"):
            parse_local_request(f"{HEX} {'0' * 32} what", source="notion")

    def test_a_page_and_a_task_together_are_refused(self):
        with pytest.raises(LocalRequestError, match="One task at a time"):
            parse_local_request(f"{HEX} 868j1zcc7 what", source="comments")

    def test_an_attachment_link_still_belongs_to_attachment(self):
        with pytest.raises(LocalRequestError, match="use /attachment"):
            parse_local_request("https://docs.google.com/spreadsheets/d/abc what", source="notion")

    def test_a_missing_question_shows_the_notion_example(self):
        with pytest.raises(LocalRequestError, match="/notion https://www.notion.so"):
            parse_local_request(LINK, source="notion")


class TestNarrowing:
    def test_the_prefix_follows_the_id_shape(self):
        assert source_prefix_for("868j1zcc7") == "https://app.clickup.com/t/868j1zcc7"
        assert source_prefix_for(HEX) == f"https://www.notion.so/{HEX}"

    def test_the_writer_names_the_right_place(self):
        assert where_for({"source": "notion"}) == "the Notion pages"
        assert where_for({"source": "notion", "task_id": HEX}) == "this Notion page"
        assert where_for({"source": "comments", "task_id": HEX}) == "this page's comments"
        assert where_for({"source": "comments", "task_id": "868j1zcc7"}) == "this task's comments"
        assert where_for({"source": "clickup"}) == "the ClickUp tasks"
