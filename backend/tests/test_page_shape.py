"""A stored page has the shape of a corpus page, whatever the upload was.

The corpus is the 2,098 HubSpot pages the Vault was built on. Measured on
2026-09-08, they use exactly these line kinds: one `#` title per page, `##` to
`####` sections, `* ` bullets nested at three spaces, `1. ` numbers, pipe tables
with the dash line second, fenced code with or without a language, quotes,
prose. Anything the poll stores has to be made of the same parts, or the
chunker cuts it differently from everything around it.

These are shape rules, not content checks: the readers' own tests cover what
each construct becomes. This file guards the contract between them and the
chunker.
"""

from __future__ import annotations

import base64
import io
import re

import docx

from clickup import documents, readers
from clickup.model import Task
from test_clickup_model import task_payload
from test_clickup_pdf import body_lines, pdf_bytes

CORPUS_LINE_KINDS = {
    "h1", "h2", "h3", "h4", "h5+", "bullet", "bullet-nested", "dash-bullet", "numbered",
    "numbered-nested", "table-sep", "table-row", "fence-lang", "fence", "blank", "quote",
    "html-tag", "prose",
}
CORPUS_NESTED_INDENT = 3

KINDS = [
    ("h1", r"^# "), ("h2", r"^## "), ("h3", r"^### "), ("h4", r"^#### "), ("h5+", r"^#{5,} "),
    ("bullet", r"^\* "), ("bullet-nested", r"^ +\* "), ("dash-bullet", r"^- "),
    ("numbered", r"^\d+\. "), ("numbered-nested", r"^ +\d+\. "),
    ("table-sep", r"^\|\s*-{3}"), ("table-row", r"^\|"), ("fence-lang", r"^```\w"),
    ("fence", r"^`{3,}\s*$"), ("blank", r"^\s*$"), ("quote", r"^> "), ("html-tag", r"^<\w"),
    ("prose", r"."),
]

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def line_kind(line: str) -> str:
    for name, pattern in KINDS:
        if re.match(pattern, line):
            return name
    return "prose"


def stored_page(extension: str, name: str, data: bytes) -> str:
    """The page body exactly as the poll composes it, front matter aside."""
    payload = task_payload(
        attachments=[
            {"id": "att-1", "title": name, "extension": extension, "size": len(data), "url": "https://files/x"}
        ]
    )
    task = Task.parse(payload)
    markdown = readers.to_markdown(data, extension, filename=name)
    return documents.attachment_document(task, task.attachments[0], markdown).markdown


def assert_corpus_shape(body: str) -> None:
    lines = body.splitlines()
    used = {line_kind(line) for line in lines}
    assert used <= CORPUS_LINE_KINDS, f"line kinds the corpus never uses: {used - CORPUS_LINE_KINDS}"
    assert lines[0].startswith("# "), "the page starts with the task's title"
    assert sum(line.startswith("# ") for line in lines) == 1, "one # per page, like a corpus page"
    for match in re.finditer(r"(?m)^( +)\* ", body):
        assert len(match.group(1)) == CORPUS_NESTED_INDENT
    block: list[str] = []
    for line in lines + [""]:
        if line.startswith("|"):
            block.append(line)
        elif block:
            assert len(block) > 1 and re.match(r"^\|\s*-{3}", block[1]), f"dash line second: {block[0]}"
            block = []
    assert body.count("\n```") % 2 == 0, "balanced fences"
    for heading in (line for line in lines if line.startswith("#")):
        assert "**" not in heading, heading
    assert "![" not in body and "<img" not in body, "images are dropped"


def rich_docx() -> bytes:
    d = docx.Document()
    d.add_heading("Report", level=0)
    d.add_heading("Findings", level=1)
    p = d.add_paragraph("The connector was ")
    p.add_run("replaced").bold = True
    d.add_heading("Detail", level=2)
    d.add_paragraph("Parent", style="List Bullet")
    d.add_paragraph("Child", style="List Bullet 2")
    d.add_paragraph("Step one", style="List Number")
    d.add_heading("Deeper", level=3)
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Scenario"
    table.cell(0, 1).text = "Result"
    table.cell(1, 0).text = "Cancel"
    table.cell(1, 1).text = "PASS"
    for line in ["def handle(event):", "    return None"]:
        d.add_paragraph().add_run(line).font.name = "Consolas"
    box = d.add_table(rows=1, cols=1).cell(0, 0)
    box.paragraphs[0].add_run("Bottom line").bold = True
    box.add_paragraph("One path.")
    d.add_picture(io.BytesIO(PNG))
    d.add_paragraph("After the picture.")
    buffer = io.BytesIO()
    d.save(buffer)
    return buffer.getvalue()


class TestStoredPagesHaveTheCorpusShape:
    def test_a_word_file_with_every_construct(self):
        body = stored_page("docx", "report.docx", rich_docx())

        assert_corpus_shape(body)
        assert "## Report" in body and "## Findings" in body and "### Detail" in body and "#### Deeper" in body
        assert "* Parent\n   * Child" in body
        assert "| Scenario | Result |\n| --- | --- |\n| Cancel | PASS |" in body
        assert "```\ndef handle(event):\n    return None\n```" in body
        assert "### Bottom line\n\nOne path." in body
        assert "After the picture." in body

    def test_a_pdf_with_headings_lists_and_furniture(self):
        def page(number: int, lines: list) -> list:
            return [
                (9, 72, 770, "Acme - Playbook"),
                *lines,
                (9, 300, 30, f"Page {number} of 2"),
            ]

        first = page(1, [(24, 72, 700, "Sales Playbook"), *body_lines(660, ["• First point", "1. Log the call"])])
        second = page(2, body_lines(700, ["Body of the second page that wraps onto", "a second line."]))
        body = stored_page("pdf", "playbook.pdf", pdf_bytes([first, second]))

        assert_corpus_shape(body)
        assert "## Sales Playbook" in body
        assert "* First point" in body and "1. Log the call" in body
        assert "Acme - Playbook" not in body and "Page 1" not in body
        assert "Body of the second page that wraps onto a second line." in body

    def test_an_html_page(self):
        html = (
            b"<html><body><nav>Home</nav><article><h1>Globe icon</h1><p>Shown on <b>posts</b>.</p>"
            b"<h2>Rules</h2><ul><li>One</li><li>Two</li></ul>"
            b"<table><tr><th>Page</th><th>To</th></tr><tr><td>fr</td><td>en</td></tr></table>"
            b'<img src="globe.png" alt="globe"><p>The end of the article text.</p></article></body></html>'
        )
        body = stored_page("html", "globe.html", html)

        assert_corpus_shape(body)
        assert "## Globe icon" in body and "### Rules" in body
        assert "* One\n* Two" in body
        assert "| Page | To |\n| --- | --- |\n| fr | en |" in body

    def test_a_markdown_file_keeps_its_hierarchy_under_the_task(self):
        markdown = (
            b"# Runbook\n\n## When\n\n* A\n   * B\n\n1. One\n\n| S | M |\n| --- | --- |\n| x | y |\n\n"
            b"```python\nprint(1)\n```\n\nEnd.\n"
        )
        body = stored_page("md", "runbook.md", markdown)

        assert_corpus_shape(body)
        assert "## Runbook" in body and "### When" in body
        assert "* A\n   * B" in body
        assert "```python\nprint(1)\n```" in body

    def test_code_and_data_files_are_one_fenced_block(self):
        for extension, name, data in [
            ("py", "x.py", b"import csv\n\ndef main():\n    return 1\n"),
            ("json", "x.json", b'{"a": [1, 2]}'),
        ]:
            body = stored_page(extension, name, data)
            assert_corpus_shape(body)
            assert body.count("```") == 2
