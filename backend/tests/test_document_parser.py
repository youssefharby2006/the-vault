"""Parsing, anchoring and archive safety.

Every fixture is built in memory. Nothing here touches the network, Ollama,
PostgreSQL or the Claude CLI, so the suite runs the same on a CI runner as it
does on a developer machine.
"""

import io
import unittest
import zipfile

from docx import Document as DocxDocument
from openpyxl import Workbook

from documents.archive import ArchiveError, expand_archive, is_archive
from documents.parser import DocumentParser


def make_docx(paragraphs, table_rows=None) -> bytes:
    document = DocxDocument()
    for text in paragraphs:
        document.add_paragraph(text)
    if table_rows:
        table = document.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for row_index, row in enumerate(table_rows):
            for cell_index, value in enumerate(row):
                table.cell(row_index, cell_index).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def make_xlsx(rows, formula_cell=None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Budget"
    for row in rows:
        sheet.append(row)
    if formula_cell:
        coordinate, formula = formula_cell
        sheet[coordinate] = formula
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def make_zip(entries, compresslevel=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.parser = DocumentParser()

    def test_txt_blocks_are_anchored_to_their_lines(self):
        text = "First block line one\nstill first block\n\n\nSecond block\n"
        parsed = self.parser.parse("notes.txt", text.encode("utf-8"))

        self.assertEqual(parsed.content, text)
        self.assertEqual(
            [segment.locator for segment in parsed.segments],
            ["lines 1-2", "line 5"],
        )
        self.assertEqual(parsed.segments[1].text, "Second block")

    def test_csv_rows_skip_blanks_without_leaving_index_holes(self):
        csv_text = "name,value\nalpha,1\n\nbeta,2\n"
        parsed = self.parser.parse("data.csv", csv_text.encode("utf-8"))

        # Header is row 1, so data rows are numbered from 2 and the blank row
        # keeps its number while producing no segment.
        self.assertEqual(
            [segment.locator for segment in parsed.segments],
            ["row 2", "row 4"],
        )
        self.assertEqual(
            [segment.index for segment in parsed.segments],
            [0, 1],
        )

    def test_docx_separates_paragraphs_from_table_rows(self):
        data = make_docx(
            ["Intro paragraph"],
            table_rows=[["Field", "Target"], ["dealstage", "pipeline_stage"]],
        )
        parsed = self.parser.parse("runbook.docx", data)

        kinds = [segment.kind for segment in parsed.segments]
        self.assertEqual(kinds, ["paragraph", "table_row", "table_row"])
        self.assertEqual(parsed.segments[0].locator, "¶ 1")
        self.assertEqual(parsed.segments[1].locator, "table 1, row 1")
        self.assertIn("dealstage | pipeline_stage", parsed.content)

    def test_existing_documents_still_parse_without_segments_required(self):
        parsed = self.parser.parse("plain.txt", b"only line")
        # `content` is what the answer path reads and must be unchanged by the
        # addition of segments.
        self.assertEqual(parsed.content, "only line")
        self.assertEqual(parsed.metadata["line_count"], 1)

    def test_unsupported_extension_is_rejected(self):
        with self.assertRaises(ValueError):
            self.parser.parse("thing.exe", b"data")

    def test_zip_is_not_a_document_type(self):
        # Archives are containers handled before parsing, never a format.
        self.assertNotIn(".zip", DocumentParser.SUPPORTED_EXTENSIONS)
        with self.assertRaises(ValueError):
            self.parser.parse("bundle.zip", b"PK")


class XlsxTests(unittest.TestCase):
    def setUp(self):
        self.parser = DocumentParser()

    def test_rows_are_anchored_by_sheet_and_row(self):
        data = make_xlsx([["Item", "Cost"], ["Licence", 100]])
        parsed = self.parser.parse("budget.xlsx", data)

        row_segments = [s for s in parsed.segments if s.kind == "sheet_row"]
        self.assertEqual(
            [segment.locator for segment in row_segments],
            ["Budget!1", "Budget!2"],
        )
        self.assertEqual(parsed.metadata["sheet_names"], ["Budget"])

    def test_formula_keeps_its_own_cell_segment(self):
        data = make_xlsx(
            [["Item", "Cost"], ["Licence", 100], ["Total", None]],
            formula_cell=("B4", "=SUM(B2:B3)"),
        )
        parsed = self.parser.parse("budget.xlsx", data)

        cells = [segment for segment in parsed.segments if segment.kind == "cell"]
        self.assertEqual(len(cells), 1)
        self.assertEqual(cells[0].locator, "Budget!B4")
        self.assertEqual(cells[0].text, "=SUM(B2:B3)")

    def test_uncalculated_workbook_reports_no_cached_value(self):
        # openpyxl evaluates nothing, and a workbook written by a library has
        # never been calculated, so the stored value is genuinely absent. It
        # must read as unknown rather than as zero.
        data = make_xlsx(
            [["Item", "Cost"], ["Licence", 100]],
            formula_cell=("B3", "=SUM(B2:B2)"),
        )
        parsed = self.parser.parse("budget.xlsx", data)

        cells = [segment for segment in parsed.segments if segment.kind == "cell"]
        self.assertIsNone(cells[0].value)
        self.assertFalse(parsed.metadata["formulas_evaluated"])
        self.assertEqual(parsed.metadata["formula_cells"], 1)
        self.assertEqual(parsed.metadata["formula_cells_with_cached_value"], 0)


class ArchiveTests(unittest.TestCase):
    def test_members_carry_their_internal_path(self):
        data = make_zip([("docs/notes.txt", b"hello"), ("top.txt", b"world")])
        members = expand_archive("bundle.zip", data)

        self.assertEqual(
            sorted((m.name, m.internal_path) for m in members),
            [("notes.txt", "docs/notes.txt"), ("top.txt", "top.txt")],
        )
        self.assertTrue(all(m.archive_name == "bundle.zip" for m in members))

    def test_directories_are_not_members(self):
        data = make_zip([("docs/", b""), ("docs/a.txt", b"a")])
        members = expand_archive("bundle.zip", data)
        self.assertEqual([m.internal_path for m in members], ["docs/a.txt"])

    def test_traversing_path_is_refused(self):
        data = make_zip([("../escape.txt", b"x")])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data)

    def test_absolute_path_is_refused(self):
        data = make_zip([("/etc/passwd", b"x")])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data)

    def test_nested_archive_is_refused_rather_than_recursed(self):
        inner = make_zip([("a.txt", b"a")])
        data = make_zip([("inner.zip", inner)])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data)

    def test_entry_count_limit(self):
        data = make_zip([(f"f{i}.txt", b"x") for i in range(5)])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data, max_entries=2)

    def test_per_entry_size_limit(self):
        data = make_zip([("big.txt", b"x" * 100)])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data, max_entry_bytes=10)

    def test_total_size_limit(self):
        data = make_zip([("a.txt", b"x" * 60), ("b.txt", b"y" * 60)])
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", data, max_total_bytes=100)

    def test_compression_ratio_limit_catches_a_bomb(self):
        # Highly compressible payload: small on disk, large expanded, and
        # within any size limit generous enough to be useful.
        data = make_zip([("bomb.txt", b"0" * 2_000_000)])
        with self.assertRaises(ArchiveError):
            expand_archive(
                "bomb.zip",
                data,
                max_entry_bytes=10_000_000,
                max_total_bytes=10_000_000,
                max_ratio=10,
            )

    def test_not_a_zip_is_reported_cleanly(self):
        with self.assertRaises(ArchiveError):
            expand_archive("bundle.zip", b"not a zip at all")

    def test_is_archive_only_matches_archives(self):
        self.assertTrue(is_archive("bundle.ZIP"))
        self.assertFalse(is_archive("report.pdf"))


if __name__ == "__main__":
    unittest.main()
