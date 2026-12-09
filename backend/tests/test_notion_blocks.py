"""Rendering a Notion block tree as the markdown the pipeline chunks."""

from __future__ import annotations

import pytest

from notion.blocks import MAX_DEPTH, render_page


def rt(text, href=None):
    return [{"plain_text": text, "href": href}]


def block(kind, text="", *, id="b", children=False, **payload):
    body = {"rich_text": rt(text)} if text or kind not in {"table", "divider", "image"} else {}
    body.update(payload)
    return {"id": id, "type": kind, "has_children": children, kind: body}


class Tree:
    def __init__(self, children: dict[str, list[dict]]):
        self.children = children
        self.calls: list[str] = []

    def __call__(self, block_id: str) -> list[dict]:
        self.calls.append(block_id)
        return self.children.get(block_id, [])


class TestShapes:
    def test_headings_lists_and_code_take_the_corpus_page_shape(self):
        tree = Tree({
            "page": [
                block("heading_1", "Setup", id="h"),
                block("paragraph", "First do this.", id="p"),
                block("bulleted_list_item", "one", id="l1", children=True),
                block("numbered_list_item", "step a", id="n1"),
                block("numbered_list_item", "step b", id="n2"),
                block("to_do", "ship it", id="t", checked=True),
                block("code", "print(1)", id="c", language="python"),
                block("quote", "said so", id="q"),
                block("divider", id="d"),
            ],
            "l1": [block("bulleted_list_item", "nested", id="l2")],
        })
        rendered = render_page(tree, "page")
        assert rendered.markdown == (
            "## Setup\n\nFirst do this.\n\n* one\n   * nested\n1. step a\n2. step b\n* [x] ship it\n"
            "```python\nprint(1)\n```\n\n> said so\n\n---"
        )
        assert rendered.file_blocks == []

    def test_a_table_is_pipe_rows_with_a_separator(self):
        tree = Tree({
            "page": [block("table", id="tbl", has_column_header=True)],
            "tbl": [
                {"id": "r1", "type": "table_row", "table_row": {"cells": [rt("Status"), rt("Who")]}},
                {"id": "r2", "type": "table_row", "table_row": {"cells": [rt("Active"), rt("CEM | Ops")]}},
            ],
        })
        assert render_page(tree, "page").markdown == "| Status | Who |\n| --- | --- |\n| Active | CEM \\| Ops |"

    def test_a_hosted_file_is_collected_and_an_external_one_is_a_link(self):
        tree = Tree({"page": [
            {"id": "f1", "type": "file", "has_children": False,
             "file": {"type": "file", "name": "report.pdf", "file": {"url": "https://s3/x/report.pdf?sig=1"}}},
            {"id": "f2", "type": "pdf", "has_children": False,
             "pdf": {"type": "external", "external": {"url": "https://example.com/brief.pdf"}}},
        ]})
        rendered = render_page(tree, "page")
        [hosted] = rendered.file_blocks
        assert hosted.block_id == "f1" and hosted.name == "report.pdf" and hosted.extension == "pdf"
        assert hosted.url == "https://s3/x/report.pdf?sig=1"
        assert "File: report.pdf" in rendered.markdown
        assert "File: attachment (https://example.com/brief.pdf)" in rendered.markdown

    def test_child_pages_are_named_but_never_descended(self):
        tree = Tree({
            "page": [{"id": "cp", "type": "child_page", "has_children": True, "child_page": {"title": "Sub"}}],
            "cp": [block("paragraph", "must not appear", id="x")],
        })
        rendered = render_page(tree, "page")
        assert rendered.markdown == "Sub-page: Sub"
        assert "cp" not in tree.calls

    def test_archived_blocks_and_images_are_skipped_and_links_kept(self):
        tree = Tree({"page": [
            {**block("paragraph", "gone", id="a"), "archived": True},
            block("image", id="i", children=True),
            block("bookmark", "the sheet", id="bm", url="https://docs.google.com/spreadsheets/d/abc"),
            block("callout", "note", id="co"),
        ]})
        assert render_page(tree, "page").markdown == (
            "[the sheet](https://docs.google.com/spreadsheets/d/abc)\n\n> note"
        )
        assert "i" not in tree.calls

    def test_a_tree_too_deep_is_refused_rather_than_stored_partially(self):
        children = {"page": [block("bulleted_list_item", "0", id="d0", children=True)]}
        for depth in range(MAX_DEPTH + 1):
            children[f"d{depth}"] = [block("bulleted_list_item", str(depth + 1), id=f"d{depth + 1}", children=True)]
        with pytest.raises(RuntimeError, match="incomplete read"):
            render_page(Tree(children), "page")

    def test_fetch_errors_escape_to_the_caller(self):
        def boom(_):
            raise ConnectionError("down")

        with pytest.raises(ConnectionError):
            render_page(boom, "page")
