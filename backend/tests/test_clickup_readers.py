"""The trust boundary in front of the shared document parser."""

from __future__ import annotations

import io

import pytest

from clickup.readers import UnreadableDocument, supported_extensions, to_markdown


def docx_bytes(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    import docx

    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)

    if table:
        rendered = document.add_table(rows=len(table), cols=len(table[0]))
        for row_index, row in enumerate(table):
            for cell_index, value in enumerate(row):
                rendered.cell(row_index, cell_index).text = value

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def xlsx_bytes(rows: list[list[str]]) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class TestMagicNumbers:
    """extension is a filename somebody typed; the bytes are the evidence."""

    def test_html_claiming_to_be_a_pdf_is_rejected(self):
        payload = b"<html><body>login required</body></html>" + b"x" * 500
        with pytest.raises(UnreadableDocument, match="header does not match"):
            to_markdown(payload, "pdf")

    def test_a_pdf_claiming_to_be_a_docx_is_rejected(self):
        with pytest.raises(UnreadableDocument, match="header does not match"):
            to_markdown(b"%PDF-1.7\n" + b"x" * 500, "docx")

    def test_a_real_docx_passes_the_header_check(self):
        data = docx_bytes(["A" * 300])
        assert to_markdown(data, "docx").startswith("A")

    def test_a_pdf_claiming_to_be_an_xlsx_is_rejected(self):
        with pytest.raises(UnreadableDocument, match="header does not match"):
            to_markdown(b"%PDF-1.7\n" + b"x" * 500, "xlsx")

    def test_a_real_xlsx_passes_the_header_check_and_yields_its_cells(self):
        """The parser gained xlsx with the sanitizer port; the reader
        derives its formats from the parser, so it gained it too."""
        data = xlsx_bytes([["Region", "Deals"], ["Gulf", "42"]])
        rendered = to_markdown(data, "xlsx")
        assert "Gulf" in rendered and "42" in rendered


class TestRefusals:
    def test_empty_download_is_refused(self):
        with pytest.raises(UnreadableDocument, match="empty download"):
            to_markdown(b"", "pdf")

    def test_unsupported_extension_is_refused(self):
        with pytest.raises(UnreadableDocument, match="no reader"):
            to_markdown(b"anything", "pptx")

    def test_a_document_with_no_text_at_all_is_refused(self):
        """What a scanned PDF looks like: parses fine, yields nothing. There is
        nothing to chunk, so this is refused at every setting of the floor."""
        data = docx_bytes([])
        with pytest.raises(UnreadableDocument, match="no text at all"):
            to_markdown(data, "docx")

    def test_a_floor_when_set_turns_away_short_parses(self, monkeypatch):
        from clickup import config
        monkeypatch.setattr(config, "MIN_PARSED_CHARS", 200)
        with pytest.raises(UnreadableDocument, match="below the"):
            to_markdown(docx_bytes(["tiny"]), "docx")

    def test_no_floor_accepts_any_text(self, monkeypatch):
        from clickup import config
        monkeypatch.setattr(config, "MIN_PARSED_CHARS", 0)
        assert to_markdown(docx_bytes(["tiny"]), "docx") == "tiny"

    def test_corrupt_bytes_raise_unreadable_rather_than_escaping(self):
        """pypdf raises its own types; none of them should reach the poll loop."""
        with pytest.raises(UnreadableDocument):
            to_markdown(b"%PDF-1.7\n" + b"\x00garbage" * 200, "pdf")


class TestExtraction:
    def test_paragraphs_are_kept(self):
        body = "Findings paragraph. " * 20
        assert "Findings paragraph." in to_markdown(docx_bytes([body]), "docx")

    def test_table_content_survives(self):
        data = docx_bytes(
            ["Header text. " * 30],
            table=[["Metric", "Value"], ["Opens", "1234"]],
        )
        markdown = to_markdown(data, "docx")
        assert "Opens" in markdown and "1234" in markdown

    def test_filename_suffix_is_derived_from_the_verified_extension(self):
        """The parser dispatches on the suffix, so a mislabelled name must not win."""
        data = docx_bytes(["B" * 300])
        assert to_markdown(data, "docx", filename="report-no-suffix").startswith("B")

    def test_there_is_no_floor_by_default(self):
        from clickup import config
        assert config.MIN_PARSED_CHARS == 0


def test_capability_is_read_from_the_shared_parser():
    """Adding a format to DocumentParser must not leave this quietly rejecting it."""
    assert {"pdf", "docx"} <= supported_extensions()
