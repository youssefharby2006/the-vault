"""What on a page is a document, what it is called, and what it links to."""

from __future__ import annotations

import pytest

from notion import config
from notion.comments import comment_document
from notion.documents import (
    comment_thread_url,
    context_header,
    eligible_files,
    file_document,
    file_source_url,
    page_document,
    page_is_eligible,
)
from notion.model import FileBlock, NotionComment, Page
from notion.references import references_for

HEX = "3d3e594a4130808d941fdd026c2ffb72"


def page(**overrides) -> Page:
    fields = dict(
        id=HEX, title="Onboarding Checklist", last_edited_ms=1_700_000_000_000,
        parent_type="database_id", parent_id="a" * 32, parent_title="Client Projects",
        has_status=True, status_name="Done", sensitivity="",
    )
    fields.update(overrides)
    return Page(**fields)


class Report:
    def __init__(self):
        self.skips: list[str] = []

    def file_skipped(self, reason: str) -> None:
        self.skips.append(reason)


class TestEligibility:
    def test_a_finished_page_in_scope_is_eligible(self, monkeypatch):
        monkeypatch.setattr(config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
        assert page_is_eligible(page()) == (True, "")

    def test_a_draft_row_is_not(self, monkeypatch):
        monkeypatch.setattr(config, "FINISHED_STATUS_NAMES", frozenset({"done"}))
        ok, why = page_is_eligible(page(status_name="Draft"))
        assert not ok and "Draft" in why

    def test_archived_wins_over_everything(self):
        ok, why = page_is_eligible(page(archived=True))
        assert not ok and "archived" in why

    def test_the_parent_allowlist_and_blocklist(self, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_PARENT_IDS", frozenset({"a" * 32}))
        monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset())
        assert page_is_eligible(page())[0]
        assert not page_is_eligible(page(parent_id="b" * 32))[0]
        monkeypatch.setattr(config, "BLOCKED_PARENT_IDS", frozenset({"a" * 32}))
        assert not page_is_eligible(page())[0]


class TestTheDocument:
    def test_the_header_is_in_the_text_and_the_identity_is_the_page_url(self, monkeypatch):
        monkeypatch.setattr(config, "SENSITIVITY", "internal")
        doc = page_document(page(), "## Steps\n\n* one")
        assert doc.source_path == doc.source_url == f"https://www.notion.so/{HEX}"
        assert doc.key == f"notion_onboarding-checklist_{HEX}_page"
        assert doc.markdown.startswith(
            "# Onboarding Checklist\n\nProject: Client Projects\nStatus: Done\nLast edited: 2023-11-14\n"
            f"Source: https://www.notion.so/{HEX}\n\n## Steps"
        )
        assert doc.metadata["notion_page_id"] == HEX
        assert doc.metadata["notion_last_edited"] == 1_700_000_000_000
        assert doc.metadata["sensitivity"] == "internal"
        assert doc.metadata["document_kind"] == "notion-page"

    def test_the_pages_own_sensitivity_wins(self):
        doc = page_document(page(sensitivity="L2_internal", extra={"nature": "people_policy"}), "body")
        assert doc.sensitivity == "L2_internal"
        assert doc.metadata["notion_nature"] == "people_policy"

    def test_an_empty_body_is_no_document(self):
        assert page_document(page(), "   ") is None

    def test_a_body_over_the_ceiling_is_skipped_and_counted(self, monkeypatch):
        monkeypatch.setattr(config, "MAX_DOCUMENT_CHARS", 10)
        report = Report()
        assert page_document(page(), "x" * 11, report=report) is None
        assert len(report.skips) == 1 and "NOTION_MAX_DOCUMENT_CHARS" in report.skips[0]

    def test_a_file_is_addressed_by_its_block_under_the_page(self):
        block = FileBlock(block_id="0f0f0f0f-0000-4000-8000-000000000001", name="report.pdf", url="signed")
        doc = file_document(page(), block, "text of the report")
        assert doc.source_url == f"https://www.notion.so/{HEX}?file=0f0f0f0f000040008000000000000001"
        assert doc.source_url == file_source_url(page(), block)
        assert doc.title == "report.pdf" and doc.kind == "file"
        assert "Attachment: report.pdf" in doc.markdown
        assert doc.metadata["file_extension"] == "pdf"
        assert comment_thread_url(page()) == f"https://www.notion.so/{HEX}?comments=1"

    def test_the_header_names_only_what_the_page_has(self):
        header = context_header(page(parent_title="", has_status=False, last_edited_ms=0))
        assert header == f"# Onboarding Checklist\n\nSource: https://www.notion.so/{HEX}\n"


class TestWhichUploadsAreIndexed:
    def upload(self, name, url="signed"):
        return FileBlock(block_id="b1", name=name, url=url)

    @pytest.mark.parametrize("name", ["report.pdf", "brief.docx", "notes.txt", "t.dotm"])
    def test_indexed_types_are_kept(self, name):
        assert eligible_files(page(), [self.upload(name)]) == [self.upload(name)]

    @pytest.mark.parametrize("name", ["tracker.xlsx", "deck.pptx", "shot.png", "video.mp4", "noext"])
    def test_everything_else_is_counted_not_indexed(self, name):
        report = Report()
        assert eligible_files(page(), [self.upload(name)], report) == []
        assert len(report.skips) == 1
        # Identifiers only, never the file's name (FR-30).
        assert name not in report.skips[0] and "?file=b1" in report.skips[0]

    def test_a_file_without_a_url_is_counted(self):
        report = Report()
        assert eligible_files(page(), [self.upload("a.pdf", url="")], report) == []
        assert "no download url" in report.skips[0]


class TestComments:
    def comment(self, cid, text, author="u1", discussion="d1", when="2026-09-10T12:00:00Z"):
        from notion.model import iso_to_ms

        return NotionComment(id=cid, discussion_id=discussion, text=text, author_id=author, created_ms=iso_to_ms(when))

    def test_one_document_per_page_with_replies_quoted(self):
        doc = comment_document(
            page(),
            [self.comment("c1", "Can we ship Thursday?"), self.comment("c2", "Yes, confirmed.", author="u2")],
            {"u1": "Omar", "u2": "Rania"},
        )
        assert doc.source_url == f"https://www.notion.so/{HEX}?comments=1"
        assert doc.key == f"notion_onboarding-checklist_{HEX}_comments"
        assert doc.markdown == (
            "# Discussion on: Onboarding Checklist\n\nParent: Client Projects\nStatus: Done\nComments: 2\n"
            f"Source: https://www.notion.so/{HEX}\n\n"
            "**Omar** wrote on 2026-09-10:\n\nCan we ship Thursday?\n\n"
            "**Rania** replied on 2026-09-10:\n\n> Yes, confirmed.\n\n"
        )
        assert doc.metadata["notion_comment_count"] == 2 and doc.metadata["document_kind"] == "page-comments"

    def test_ignored_authors_and_empty_threads_produce_nothing(self, monkeypatch):
        monkeypatch.setattr(config, "IGNORED_COMMENT_AUTHORS", frozenset({"notionbot"}))
        assert comment_document(page(), [self.comment("c1", "reminder", author="bot")], {"bot": "NotionBot"}) is None
        assert comment_document(page(), [], {}) is None

    def test_an_unknown_author_is_named_unknown(self):
        doc = comment_document(page(), [self.comment("c1", "hi")], {})
        assert "**unknown** wrote" in doc.markdown


class TestReferences:
    def test_external_links_are_references_and_notion_links_are_not(self):
        markdown = (
            "See [Client Experience](https://app.notion.com/p/353d52a5aec081578458cb5c1be9f774)\n"
            "Budget sheet: https://docs.google.com/spreadsheets/d/abc/edit#gid=0\n"
            "https://www.loom.com/share/xyz and https://prod-files-secure.s3.us-west-2.amazonaws.com/x/y.pdf "
            "and https://app.clickup.com/t/868j1zcc7"
        )
        comments = [NotionComment(id="c1", discussion_id="d", text="also https://knowledge.hubspot.com/x", author_id="u", created_ms=0)]
        found = references_for(page(), markdown, comments)
        by_url = {ref.url: ref for ref in found}
        assert set(by_url) == {
            "https://docs.google.com/spreadsheets/d/abc",
            "https://www.loom.com/share/xyz",
            "https://knowledge.hubspot.com/x",
        }
        sheet = by_url["https://docs.google.com/spreadsheets/d/abc"]
        assert sheet.origin == "notion" and sheet.task_id == HEX and sheet.task_url == page().url
        assert sheet.list_id == "a" * 32 and sheet.list_name == "Client Projects"
        assert sheet.found_in == "description" and sheet.title == "Budget sheet"
        assert sheet.provider == "google_sheets"
        hubspot = by_url["https://knowledge.hubspot.com/x"]
        assert hubspot.found_in == "comment" and hubspot.comment_id == "c1"
        assert hubspot.title == "Web page (knowledge.hubspot.com)"

    def test_a_link_seen_twice_is_one_reference(self):
        found = references_for(page(), "https://example.com/a https://example.com/a", None)
        assert len(found) == 1
