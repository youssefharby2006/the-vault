"""Reading a folder of exported Notion pages as though it were the workspace."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from notion.export import ExportClient, ExportGone, body_markdown, read_export

HEX = "352d52a5aec08095a303c534108b3f79"
PARENT = "353d52a5aec08188a296c362b4e6915b"

EXPORT = f'''---
id: {HEX}
title: "Delivery Hub"
source_url: https://app.notion.com/p/{HEX}
source_hub: "Delivery Hub"
ancestors: "Delivery > Production"
nature: delivery_playbook
sensitivity: L2_internal
access_roles: ["all_staff"]
classification_rationale: "how client work is executed"
chars: 3862
origin: notion
extracted_at: 2026-06-26T20:08:09.933Z
corpus_built_at: 2026-07-30T13:36:52Z
---

Here is the result of "view" for the Page with URL https://app.notion.com/p/{HEX} as of 2026-06-26T20:08:09.933Z:
<page url="https://app.notion.com/p/{HEX}" icon="🚀" locked>
<ancestor-path>
<parent-page url="https://app.notion.com/p/{PARENT}" title="Production"/>
<ancestor-2-page url="https://app.notion.com/p/353d52a5aec080e9acced19a5e5ae218" title="Delivery Hub"/>
</ancestor-path>
<properties>
{{"title":"Delivery Hub","Status":"Active"}}
</properties>
<content>
*How we deliver.* {{color="gray"}}
# Two Sides
<columns>
\t<column ratio="66.67">
\t\t<page url="https://app.notion.com/p/353d52a5aec081578458cb5c1be9f774">Client Experience</page>
\t</column>
</columns>
<callout icon="🤝" color="purple_bg">
\t**Ways of Working**
\tHow CEMs work together.
</callout>
<database url="{{{{https://app.notion.com/p/353d52a5aec0806a8294db22aa30ebde}}}}" inline="true">Ways of Working</database>
<table>
<tr>
<td>**Status**</td>
<td>Purpose<br>and more</td>
</tr>
<tr>
<td>Active</td>
<td>Ongoing | work</td>
</tr>
</table>
Ping <mention-user url="https://www.notion.so/u1">Rania</mention-user> about the [sheet](https://docs.google.com/spreadsheets/d/abc/edit).
<empty-block/>
</content>
</page>
'''

BLANK = '''---
id: 2e7d52a5aec081c29cf9dab5e9a83525
title: "2025 Website Heros"
sensitivity: L1_general
extracted_at: 2026-01-13T03:49:13.613Z
---

<page url="https://app.notion.com/p/2e7d52a5aec081c29cf9dab5e9a83525">
<ancestor-path>
<parent-data-source url="collection://d2993e17-2df6-4629-8e1f-6be6f8e13751" name="Notion Content Index"/>
<ancestor-2-database url="https://app.notion.com/p/f5f29a0156bd40fa86a6731ab4f77199" title="Notion Content Index"/>
</ancestor-path>
<properties>
{"Content Type":"Reference","Page Title":"2025 Website Heros"}
</properties>
<blank-page>This page is blank and has no content.</blank-page>
</page>
'''

DATABASE = '''---
id: 353d52a5aec08012b825fd246cb26b62
title: "Build Standards"
extracted_at: 2026-06-26T20:08:09.933Z
---

<database url="{{https://app.notion.com/p/353d52a5aec08012b825fd246cb26b62}}" inline="true">
The title of this Database is: Build Standards
<data-sources><data-source url="{{collection://x}}"><sqlite-table>CREATE TABLE x (y TEXT)</sqlite-table></data-source></data-sources>
</database>
'''


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "corpus" / "delivery").mkdir(parents=True)
    (tmp_path / "corpus" / "delivery" / "delivery-hub.md").write_text(EXPORT, encoding="utf-8")
    (tmp_path / "corpus" / "delivery" / "blank.md").write_text(BLANK, encoding="utf-8")
    (tmp_path / "corpus" / "delivery" / "database.md").write_text(DATABASE, encoding="utf-8")
    (tmp_path / "README.md").write_text("# not a page", encoding="utf-8")
    (tmp_path / "corpus" / "delivery" / "noise.md").write_text("no front matter, no page", encoding="utf-8")
    return tmp_path


class TestOnePage:
    def test_the_page_fields_come_from_the_front_matter_and_the_ancestors(self, folder):
        exported = read_export(folder / "corpus" / "delivery" / "delivery-hub.md")
        page = exported.page
        assert page.id == HEX and page.title == "Delivery Hub"
        assert page.url == f"https://www.notion.so/{HEX}"
        assert page.parent_type == "page_id" and page.parent_id == PARENT
        assert page.parent_title == "Production"
        assert page.has_status and page.status_name == "Active"
        assert page.sensitivity == "L2_internal"
        assert page.extra["nature"] == "delivery_playbook"
        assert page.extra["access_roles"] == ["all_staff"]
        assert page.last_edited_ms > 0
        assert exported.reason == ""

    def test_the_body_is_ordinary_markdown(self, folder):
        markdown = read_export(folder / "corpus" / "delivery" / "delivery-hub.md").markdown
        assert "<" not in markdown, markdown
        assert "{color" not in markdown
        # The page's own headings are pushed down so the title stays the only `#`.
        assert "## Two Sides" in markdown and "\n# " not in f"\n{markdown}"
        assert "[Client Experience](https://app.notion.com/p/353d52a5aec081578458cb5c1be9f774)" in markdown
        assert "> **Ways of Working**\n> How CEMs work together." in markdown
        assert "[Ways of Working](https://app.notion.com/p/353d52a5aec0806a8294db22aa30ebde)" in markdown
        assert "| **Status** | Purpose and more |\n| --- | --- |\n| Active | Ongoing \\| work |" in markdown
        assert "Ping Rania about the [sheet](https://docs.google.com/spreadsheets/d/abc/edit)." in markdown
        assert "\t" not in markdown

    def test_a_blank_page_has_no_body_and_a_database_parent(self, folder):
        exported = read_export(folder / "corpus" / "delivery" / "blank.md")
        assert exported.markdown == "" and exported.reason == "a blank page"
        assert exported.page.parent_type == "database_id"
        assert exported.page.parent_id == "f5f29a0156bd40fa86a6731ab4f77199"
        assert exported.page.parent_title == "Notion Content Index"
        assert not exported.page.has_status

    def test_a_database_view_is_not_prose(self, folder):
        exported = read_export(folder / "corpus" / "delivery" / "database.md")
        assert exported.markdown == "" and "database" in exported.reason

    def test_a_file_that_is_not_a_page_is_none(self, folder):
        assert read_export(folder / "corpus" / "delivery" / "noise.md") is None

    def test_body_markdown_tolerates_a_ragged_table(self):
        out = body_markdown("<table><tr><td>a</td><td>b</td></tr><tr><td>c</td></tr></table>")
        assert out == "| a | b |\n| --- | --- |\n| c |  |"


class TestTheClient:
    def test_it_lists_pages_oldest_first_and_serves_them_by_id(self, folder):
        client = ExportClient(folder)
        pages = client.pages_edited_since(0)
        assert [p.id for p in pages] == [
            "2e7d52a5aec081c29cf9dab5e9a83525", HEX, "353d52a5aec08012b825fd246cb26b62",
        ]
        assert client.unreadable == 1  # noise.md; README.md is skipped by name
        assert client.pages_edited_since(0)[0].id == "2e7d52a5aec081c29cf9dab5e9a83525"
        assert client.get_page(HEX).title == "Delivery Hub"
        assert client.render_page(HEX).markdown.startswith("*How we deliver.*")
        assert client.render_page(HEX).file_blocks == []
        assert client.comments_for(HEX) == []
        assert client.parent_title("page_id", HEX) == "Delivery Hub"

    def test_the_cursor_is_honoured(self, folder):
        client = ExportClient(folder)
        latest = max(p.last_edited_ms for p in client.pages_edited_since(0))
        assert client.pages_edited_since(latest) == []

    def test_an_unknown_page_is_gone_not_a_crash(self, folder):
        with pytest.raises(ExportGone):
            ExportClient(folder).get_page("0" * 32)


HANDOUT = Path(os.environ.get("NOTION_HANDOUT_DIR", r"C:\Users\Omar\Downloads\int26-vault-handout\int26-vault-handout"))


@pytest.mark.skipif(not (HANDOUT / "corpus").is_dir(), reason="the handout folder is not on this machine")
class TestTheRealHandout:
    def test_every_file_reads_and_no_tag_survives(self):
        client = ExportClient(HANDOUT)
        pages = client.pages_edited_since(0)
        assert client.unreadable == 0
        assert len(pages) >= 450
        with_body = 0
        for page in pages:
            markdown = client.render_page(page.id).markdown
            if markdown:
                with_body += 1
                assert "<" not in markdown or "</" not in markdown, page.url
        assert with_body >= 120
