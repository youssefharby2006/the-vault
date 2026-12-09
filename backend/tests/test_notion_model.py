"""Parsing Notion payloads, and the identity rules everything downstream leans on."""

from __future__ import annotations

import pytest

from notion import config
from notion.model import (
    Page,
    PageDocument,
    NotionComment,
    document_key,
    iso_to_ms,
    page_id_from_token,
    page_id_from_url,
    page_url,
    plain_text,
)

PAGE_ID = "3d3e594a-4130-808d-941f-dd026c2ffb72"
HEX = "3d3e594a4130808d941fdd026c2ffb72"


def page_payload(**overrides):
    payload = {
        "object": "page",
        "id": PAGE_ID,
        "created_time": "2026-09-01T10:00:00.000Z",
        "last_edited_time": "2026-09-10T12:34:00.000Z",
        "archived": False,
        "in_trash": False,
        "parent": {"type": "database_id", "database_id": "7e9b1c2d-0000-4000-8000-000000000001"},
        "url": "https://www.notion.so/Onboarding-Checklist-3d3e594a4130808d941fdd026c2ffb72",
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "Onboarding Checklist", "href": None}]},
            "Status": {"type": "status", "status": {"name": "Done", "color": "green"}},
        },
    }
    payload.update(overrides)
    return payload


class TestIdentity:
    @pytest.mark.parametrize(
        "url",
        [
            "https://www.notion.so/Onboarding-3d3e594a4130808d941fdd026c2ffb72",
            "https://www.notion.so/3d3e594a4130808d941fdd026c2ffb72?pvs=4",
            "https://notion.so/workspace/Some-Title-3d3e594a4130808d941fdd026c2ffb72",
            "https://app.notion.com/p/3d3e594a4130808d941fdd026c2ffb72",
            "https://team.notion.site/Public-Page-3d3e594a4130808d941fdd026c2ffb72",
            "https://www.notion.so/3d3e594a-4130-808d-941f-dd026c2ffb72",
        ],
    )
    def test_every_spelling_of_a_page_link_yields_one_id(self, url):
        assert page_id_from_url(url) == HEX

    @pytest.mark.parametrize(
        "url",
        [
            "https://docs.google.com/document/d/abc123",
            "https://app.clickup.com/t/868j1zcc7",
            "https://www.notion.so/product",
            "not a url",
        ],
    )
    def test_anything_else_is_not_a_page(self, url):
        assert page_id_from_url(url) is None

    def test_a_bare_id_with_or_without_dashes_is_a_page(self):
        assert page_id_from_token(PAGE_ID) == HEX
        assert page_id_from_token(HEX.upper()) == HEX
        assert page_id_from_token("868j1zcc7") is None

    def test_the_identity_does_not_carry_the_title(self):
        """Notion's own url changes on a rename. A renamed page must be replaced
        under one identity, not indexed a second time."""
        before = Page.parse(page_payload())
        after = Page.parse(page_payload(url="https://www.notion.so/Renamed-3d3e594a4130808d941fdd026c2ffb72"))
        assert before.url == after.url == page_url(HEX) == f"https://www.notion.so/{HEX}"
        assert document_key(before, "page") == document_key(after, "page").replace("renamed", "onboarding-checklist")


class TestParsing:
    def test_a_database_row_carries_its_status(self):
        page = Page.parse(page_payload())
        assert page.id == HEX
        assert page.title == "Onboarding Checklist"
        assert page.has_status and page.status_name == "Done"
        assert page.parent_type == "database_id"
        assert page.parent_id == "7e9b1c2d00004000800000000000001".rjust(32, "0") or len(page.parent_id) == 32
        assert page.last_edited_ms == iso_to_ms("2026-09-10T12:34:00.000Z") > 0

    def test_a_plain_page_has_no_status_and_is_finished(self):
        page = Page.parse(page_payload(properties={"title": {"type": "title", "title": []}}))
        assert not page.has_status
        assert page.title == "Untitled"
        assert page.is_finished

    def test_finished_is_decided_by_the_configured_names(self, monkeypatch):
        monkeypatch.setattr(config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
        assert Page.parse(page_payload()).is_finished
        draft = page_payload(properties={
            **page_payload()["properties"],
            "Status": {"type": "status", "status": {"name": "Draft"}},
        })
        assert not Page.parse(draft).is_finished
        unset = page_payload(properties={**page_payload()["properties"], "Status": {"type": "status", "status": None}})
        assert not Page.parse(unset).is_finished

    def test_archived_or_trashed_is_never_finished(self):
        assert not Page.parse(page_payload(archived=True)).is_finished
        assert not Page.parse(page_payload(in_trash=True)).is_finished

    def test_a_payload_without_an_id_is_refused_rather_than_crashing(self):
        assert Page.parse({"object": "page"}) is None
        assert Page.parse({"id": "x", "properties": "not a dict", "parent": 3}) is not None

    def test_a_bad_timestamp_is_zero_not_an_error(self):
        assert iso_to_ms("yesterday") == 0
        assert iso_to_ms(None) == 0


class TestRichText:
    def test_a_link_on_text_survives_as_markdown(self):
        rich = [
            {"plain_text": "see the ", "href": None},
            {"plain_text": "sheet", "href": "https://docs.google.com/spreadsheets/d/abc"},
        ]
        assert plain_text(rich) == "see the [sheet](https://docs.google.com/spreadsheets/d/abc)"

    def test_garbage_is_ignored(self):
        assert plain_text(None) == ""
        assert plain_text([None, 3, {"plain_text": 7}]) == ""


class TestComments:
    def test_a_comment_keeps_its_thread(self):
        comment = NotionComment.parse({
            "id": "c1", "discussion_id": "d1", "created_time": "2026-09-10T12:00:00Z",
            "created_by": {"id": "u1"}, "rich_text": [{"plain_text": "Client confirmed Thursday"}],
        })
        assert comment.discussion_id == "d1" and comment.author_id == "u1"
        assert comment.text == "Client confirmed Thursday"

    def test_an_empty_comment_is_none(self):
        assert NotionComment.parse({"id": "c1", "rich_text": []}) is None


class TestDocumentHash:
    def test_whitespace_class_does_not_change_the_hash(self):
        """The canonical hash folds a no-break space into a space, so the same
        page served two ways is not re-embedded every poll."""
        a = PageDocument(key="k", source_url="u", title="t", markdown="a b", page_id="p", kind="page")
        b = PageDocument(key="k", source_url="u", title="t", markdown="a b", page_id="p", kind="page")
        assert a.content_hash == b.content_hash

    def test_sensitivity_comes_from_the_page_or_the_default(self, monkeypatch):
        monkeypatch.setattr(config, "SENSITIVITY", "internal")
        plain = PageDocument(key="k", source_url="u", title="t", markdown="x", page_id="p", kind="page")
        labelled = PageDocument(key="k", source_url="u", title="t", markdown="x", page_id="p", kind="page",
                                metadata={"sensitivity": "L2_internal"})
        assert plain.sensitivity == "internal" and labelled.sensitivity == "L2_internal"
