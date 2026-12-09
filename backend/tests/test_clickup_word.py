"""Word files come out as Markdown in the shape of the corpus pages."""

from __future__ import annotations

import io
import logging

import docx
import pytest
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn

from clickup import readers
from clickup.readers import UnreadableDocument, to_markdown
from clickup.word import word_to_markdown


def save(document) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def add_link(paragraph, text: str, url: str) -> None:
    """python-docx reads hyperlinks but does not write them; build one by hand."""
    part = paragraph.part
    relationship_id = part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship_id)
    run = OxmlElement("w:r")
    node = OxmlElement("w:t")
    node.text = text
    run.append(node)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def set_numbering(paragraph, num_id: int, level: int) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), str(level))
    num = OxmlElement("w:numId")
    num.set(qn("w:val"), str(num_id))
    num_pr.append(ilvl)
    num_pr.append(num)
    p_pr.append(num_pr)


def style_num_id(document, style_name: str) -> int:
    return document.styles[style_name].element.pPr.numPr.numId.val


class TestHeadings:
    def test_styles_map_to_levels_under_the_task_title(self):
        document = docx.Document()
        document.add_heading("Report", level=0)
        document.add_heading("Findings", level=1)
        document.add_heading("Detail", level=2)
        document.add_paragraph("Body.")

        out = word_to_markdown(save(document))

        assert out.splitlines()[0] == "## Report"
        assert "\n## Findings\n" in out
        assert "\n### Detail\n" in out

    def test_a_heading_carries_no_bold_markers(self):
        document = docx.Document()
        heading = document.add_heading("", level=1)
        heading.add_run("Findings").bold = True

        assert "## Findings" in word_to_markdown(save(document))
        assert "**" not in word_to_markdown(save(document))

    def test_a_short_all_bold_paragraph_is_a_heading(self):
        document = docx.Document()
        document.add_paragraph().add_run("Executive Summary").bold = True
        document.add_paragraph("Seven defects were found.")
        document.add_paragraph().add_run("Open decision").bold = True

        out = word_to_markdown(save(document))

        assert out.startswith("## Executive Summary\n")
        assert "\n## Open decision" in out

    def test_a_bold_sentence_is_not_a_heading(self):
        document = docx.Document()
        document.add_paragraph().add_run("Do not run this before Friday.").bold = True
        document.add_paragraph().add_run(
            "This entire warning paragraph is bold and runs on for well over eighty characters in total."
        ).bold = True

        out = word_to_markdown(save(document))

        assert "#" not in out
        assert "**Do not run this before Friday.**" in out

    def test_bold_headings_sit_below_styled_ones(self):
        document = docx.Document()
        document.add_heading("Findings", level=1)
        document.add_paragraph().add_run("Test matrix").bold = True

        out = word_to_markdown(save(document))

        assert "## Findings" in out
        assert "### Test matrix" in out


class TestTables:
    def test_a_table_stays_where_it_is(self):
        document = docx.Document()
        document.add_paragraph("Before the table.")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Field"
        table.cell(0, 1).text = "Value"
        table.cell(1, 0).text = "Status"
        table.cell(1, 1).text = "PASS"
        document.add_paragraph("After the table.")

        out = word_to_markdown(save(document))

        assert out == (
            "Before the table.\n\n"
            "| Field | Value |\n| --- | --- |\n| Status | PASS |\n\n"
            "After the table."
        )

    def test_a_one_column_table_is_a_callout_not_a_table(self):
        document = docx.Document()
        table = document.add_table(rows=1, cols=1)
        cell = table.cell(0, 0)
        cell.paragraphs[0].add_run("Bottom line").bold = True
        cell.add_paragraph("One ingestion path.")

        out = word_to_markdown(save(document))

        assert "|" not in out
        assert "## Bottom line\n\nOne ingestion path." in out

    def test_pipes_in_cells_are_escaped_and_empty_rows_dropped(self):
        document = docx.Document()
        table = document.add_table(rows=3, cols=2)
        table.cell(0, 0).text = "Rule"
        table.cell(0, 1).text = "Value"
        table.cell(1, 0).text = "a | b"
        table.cell(1, 1).text = "either"

        out = word_to_markdown(save(document))

        assert "| a \\| b | either |" in out
        assert out.count("\n|") == 2, "the empty third row is gone"


class TestCode:
    def test_monospace_paragraphs_become_one_fenced_block_with_indentation(self):
        document = docx.Document()
        document.add_paragraph("Paste this into the function.")
        for line in ["def handle(event):", "    return enqueue(event['id'])"]:
            run = document.add_paragraph().add_run(line)
            run.font.name = "Consolas"
        document.add_paragraph("Then deploy.")

        out = word_to_markdown(save(document))

        assert out == (
            "Paste this into the function.\n\n"
            "```\ndef handle(event):\n    return enqueue(event['id'])\n```\n\n"
            "Then deploy."
        )

    def test_tabs_are_widened_and_an_inner_fence_lengthens_the_outer(self):
        document = docx.Document()
        for line in ["\tindented", "```"]:
            document.add_paragraph().add_run(line).font.name = "Courier New"

        out = word_to_markdown(save(document))

        assert out.startswith("````\n    indented\n```\n````")

    def test_a_code_named_style_counts_too(self):
        document = docx.Document()
        style = document.styles.add_style("Source Code", 1)
        document.add_paragraph("x = 1", style=style)

        assert word_to_markdown(save(document)) == "```\nx = 1\n```"


class TestLists:
    def test_bullets_and_numbers_from_list_styles(self):
        document = docx.Document()
        document.add_paragraph("First", style="List Bullet")
        document.add_paragraph("Second", style="List Bullet")
        document.add_paragraph("Step one", style="List Number")
        document.add_paragraph("Step two", style="List Number")

        out = word_to_markdown(save(document))

        assert "* First\n* Second" in out
        assert "1. Step one\n2. Step two" in out

    def test_nesting_from_the_level(self):
        document = docx.Document()
        document.add_paragraph("Parent", style="List Bullet")
        child = document.add_paragraph("Child")
        set_numbering(child, style_num_id(document, "List Bullet"), level=1)

        out = word_to_markdown(save(document))

        assert "* Parent\n   * Child" in out

    def test_numbering_continues_across_a_paragraph_like_word(self):
        document = docx.Document()
        document.add_paragraph("Step one", style="List Number")
        document.add_paragraph("An aside between the steps.")
        document.add_paragraph("Step two", style="List Number")

        out = word_to_markdown(save(document))

        assert "1. Step one\n\nAn aside between the steps.\n\n2. Step two" in out


class TestInline:
    def test_bold_italic_and_links(self):
        document = docx.Document()
        paragraph = document.add_paragraph("Read the ")
        paragraph.add_run("guide").bold = True
        paragraph.add_run(" or the ")
        paragraph.add_run("notes").italic = True
        paragraph.add_run(" at ")
        add_link(paragraph, "the wiki", "https://example.com/wiki")

        out = word_to_markdown(save(document))

        assert out == "Read the **guide** or the *notes* at [the wiki](https://example.com/wiki)"

    def test_a_manual_line_break_stays_a_line_break(self):
        document = docx.Document()
        paragraph = document.add_paragraph()
        paragraph.add_run("Line one").add_break()
        paragraph.add_run("Line two")

        assert word_to_markdown(save(document)) == "Line one\nLine two"

    def test_bold_markers_hug_the_words(self):
        document = docx.Document()
        paragraph = document.add_paragraph("A ")
        paragraph.add_run(" spaced ").bold = True
        paragraph.add_run("word.")

        assert word_to_markdown(save(document)) == "A **spaced** word."


def run_xml(text: str, props: str = "") -> str:
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r>'


def wrap(paragraph, tag: str, inner: str, revision: int | None = None) -> None:
    """Append `<w:tag>inner</w:tag>` to the paragraph, as Word writes a revision."""
    attrs = f' w:id="{revision}" w:author="Client" w:date="2026-09-01T00:00:00Z"' if revision else ""
    paragraph._p.append(parse_xml(f"<w:{tag} {nsdecls('w')}{attrs}>{inner}</w:{tag}>"))


class TestRunsPythonDocxDoesNotSee:
    """python-docx reads only a paragraph's direct runs, so text Word shows
    inside a tracked change or a content control used to vanish, and the page
    was indexed with the wording from before the client's review."""

    def test_a_tracked_insertion_is_read_as_accepted(self):
        document = docx.Document()
        paragraph = document.add_paragraph("The fee is ")
        wrap(paragraph, "ins", run_xml("4,000 USD per month."), revision=1)

        assert word_to_markdown(save(document)) == "The fee is 4,000 USD per month."

    def test_a_paragraph_that_is_all_insertion_is_kept(self):
        document = docx.Document()
        document.add_paragraph("First paragraph.")
        wrap(document.add_paragraph(), "ins", run_xml("Added by the client."), revision=1)

        assert word_to_markdown(save(document)) == "First paragraph.\n\nAdded by the client."

    def test_an_inline_content_control_is_read(self):
        document = docx.Document()
        paragraph = document.add_paragraph("Client: ")
        wrap(paragraph, "sdt", f"<w:sdtPr/><w:sdtContent>{run_xml('Acme Corp')}</w:sdtContent>")
        wrap(
            document.add_paragraph(),
            "sdt",
            f"<w:sdtPr/><w:sdtContent>{run_xml('A whole paragraph in a control.')}</w:sdtContent>",
        )

        assert word_to_markdown(save(document)) == (
            "Client: Acme Corp\n\nA whole paragraph in a control."
        )

    def test_an_empty_content_control_leaves_out_its_prompt(self):
        """Word's "Click or tap here to enter text." is not the author's text."""
        prompt = run_xml("Click or tap here to enter text.")
        document = docx.Document()
        paragraph = document.add_paragraph("Owner: ")
        wrap(paragraph, "sdt", f"<w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>{prompt}</w:sdtContent>")
        document.add_paragraph("Kept.")
        wrap(
            document.add_paragraph(),
            "sdt",
            f"<w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>{prompt}</w:sdtContent>",
        )

        assert word_to_markdown(save(document)) == "Owner:\n\nKept."

    def test_deleted_and_moved_away_text_stays_out(self):
        document = docx.Document()
        paragraph = document.add_paragraph("Kept ")
        wrap(paragraph, "del", run_xml("deleted "), revision=2)
        wrap(paragraph, "moveFrom", run_xml("moved away "), revision=3)
        wrap(paragraph, "moveTo", run_xml("moved here"), revision=4)

        assert word_to_markdown(save(document)) == "Kept moved here"

    def test_a_text_box_stays_out(self):
        document = docx.Document()
        paragraph = document.add_paragraph("Body")
        paragraph._p.append(parse_xml(
            f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml">'
            "<w:pict><v:shape><v:textbox><w:txbxContent>"
            "<w:p><w:r><w:t>TEXTBOX</w:t></w:r></w:p>"
            "</w:txbxContent></v:textbox></v:shape></w:pict></w:r>"
        ))

        assert word_to_markdown(save(document)) == "Body"

    def test_a_heading_and_code_inside_an_insertion_are_still_recognised(self):
        document = docx.Document()
        wrap(document.add_paragraph(), "ins", run_xml("Executive Summary", "<w:b/>"), revision=1)
        document.add_paragraph("Seven defects were found.")
        wrap(
            document.add_paragraph(),
            "ins",
            run_xml("x = 1", '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'),
            revision=2,
        )

        assert word_to_markdown(save(document)) == (
            "## Executive Summary\n\nSeven defects were found.\n\n```\nx = 1\n```"
        )


class TestThroughTheReader:
    def test_to_markdown_uses_the_structured_reader(self):
        document = docx.Document()
        document.add_heading("Findings", level=1)
        document.add_paragraph("x " * 200)

        assert to_markdown(save(document), "docx").startswith("## Findings")

    def test_a_failing_structured_read_falls_back_to_flat_text(self, monkeypatch, caplog):
        def explode(data):
            raise RuntimeError("numbering part is broken")

        monkeypatch.setitem(readers.STRUCTURED_READERS, "docx", explode)
        document = docx.Document()
        document.add_heading("Findings", level=1)
        document.add_paragraph("y " * 200)

        with caplog.at_level(logging.WARNING):
            out = to_markdown(save(document), "docx", filename="report.docx")

        assert out.startswith("Findings\n")
        assert "structured read of report.docx failed" in caplog.text

    def test_an_empty_document_is_still_refused(self):
        with pytest.raises(UnreadableDocument, match="no text at all"):
            to_markdown(save(docx.Document()), "docx")
