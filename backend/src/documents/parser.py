from __future__ import annotations

import csv
import time
from io import BytesIO, StringIO
from pathlib import Path

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

from documents.model import DocumentSegment, ParsedDocument
from timing import elapsed_ms, log_timing


class DocumentParser:
    """Turns one file's bytes into text plus addressable segments.

    Archives are not a document type. A ZIP is a container of files and is
    expanded by documents/archive.py before anything reaches this class.
    """

    SUPPORTED_EXTENSIONS = {".pdf", ".csv", ".docx", ".txt", ".xlsx"}

    def parse(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        extension = Path(filename).suffix.lower()

        if extension not in self.SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported document type: {extension}"
            )

        parsers = {
            ".pdf": self._parse_pdf,
            ".csv": self._parse_csv,
            ".docx": self._parse_docx,
            ".txt": self._parse_txt,
            ".xlsx": self._parse_xlsx,
        }

        # A large PDF or a workbook loaded twice for formulas and values is
        # seconds of work before any model is involved, and it happens inside
        # the request. The extension and the sizes are recorded; the filename
        # is not, because parsing runs before the entity registry exists and a
        # filename routinely names the client.
        started = time.perf_counter()

        try:
            parsed = parsers[extension](filename, data)
        except Exception as exc:
            log_timing(
                "parse_document",
                file_type=extension.lstrip("."),
                bytes=len(data),
                total_ms=elapsed_ms(started),
                status="error",
                error=type(exc).__name__,
            )
            raise

        log_timing(
            "parse_document",
            file_type=parsed.file_type,
            bytes=len(data),
            chars=len(parsed.content),
            segments=len(parsed.segments),
            total_ms=elapsed_ms(started),
            status="ok",
        )

        return parsed

    def _parse_pdf(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        reader = PdfReader(BytesIO(data))

        pages: list[str] = []
        segments: list[DocumentSegment] = []

        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text()

            if text and text.strip():
                stripped = text.strip()
                pages.append(stripped)
                segments.append(
                    DocumentSegment(
                        index=len(segments),
                        kind="page",
                        locator=f"p. {page_number}",
                        text=stripped,
                    )
                )

        content = "\n\n".join(pages)

        return ParsedDocument(
            name=filename,
            file_type="pdf",
            content=content,
            metadata={
                "page_count": len(reader.pages),
                "pages_with_text": len(pages),
            },
            segments=segments,
        )

    def _parse_csv(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        text = self._decode_text(data)

        reader = csv.reader(StringIO(text))
        rows = list(reader)

        if not rows:
            return ParsedDocument(
                name=filename,
                file_type="csv",
                content="",
                metadata={
                    "row_count": 0,
                    "columns": [],
                },
                segments=[],
            )

        columns = rows[0]
        data_rows = rows[1:]

        # Row 1 is the header, so data rows start at 2 and the locator matches
        # what a spreadsheet application shows. `index` counts segments, not
        # rows: a blank row is skipped and must not leave a hole, because the
        # analyser cites segments by index.
        segments: list[DocumentSegment] = []

        for row_number, row in enumerate(data_rows, start=2):
            if not any(cell.strip() for cell in row):
                continue

            segments.append(
                DocumentSegment(
                    index=len(segments),
                    kind="row",
                    locator=f"row {row_number}",
                    text=", ".join(cell.strip() for cell in row),
                )
            )

        return ParsedDocument(
            name=filename,
            file_type="csv",
            content=text,
            metadata={
                "row_count": len(data_rows),
                "column_count": len(columns),
                "columns": columns,
            },
            segments=segments,
        )

    def _parse_docx(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        document = Document(BytesIO(data))

        sections: list[str] = []
        segments: list[DocumentSegment] = []

        for paragraph_number, paragraph in enumerate(
            document.paragraphs, start=1
        ):
            text = paragraph.text.strip()

            if text:
                sections.append(text)
                segments.append(
                    DocumentSegment(
                        index=len(segments),
                        kind="paragraph",
                        locator=f"¶ {paragraph_number}",
                        text=text,
                    )
                )

        table_count = len(document.tables)

        for table_number, table in enumerate(document.tables, start=1):
            for row_number, row in enumerate(table.rows, start=1):
                values = [
                    cell.text.strip()
                    for cell in row.cells
                ]

                if any(values):
                    joined = " | ".join(values)
                    sections.append(joined)
                    segments.append(
                        DocumentSegment(
                            index=len(segments),
                            kind="table_row",
                            locator=f"table {table_number}, row {row_number}",
                            text=joined,
                        )
                    )

        content = "\n\n".join(sections)

        return ParsedDocument(
            name=filename,
            file_type="docx",
            content=content,
            metadata={
                "paragraph_count": len(document.paragraphs),
                "table_count": table_count,
            },
            segments=segments,
        )

    def _parse_txt(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        text = self._decode_text(data)

        return ParsedDocument(
            name=filename,
            file_type="txt",
            content=text,
            metadata={
                "character_count": len(text),
                "line_count": len(text.splitlines()),
            },
            segments=self._text_blocks(text),
        )

    def _parse_xlsx(
        self,
        filename: str,
        data: bytes,
    ) -> ParsedDocument:
        """Read a workbook as rows, keeping formulas and cached values apart.

        openpyxl does not evaluate anything. Loading twice is what separates
        the two readings: `data_only=False` yields the formula a cell holds,
        `data_only=True` yields the value Excel last wrote into the file. A
        workbook produced by a library and never opened in Excel has no cached
        values at all, and those cells come back None. That is reported as
        absent rather than as zero, so a later stage can say the value is
        unknown instead of inventing one.
        """
        formulas = load_workbook(
            BytesIO(data), read_only=True, data_only=False
        )
        values = load_workbook(
            BytesIO(data), read_only=True, data_only=True
        )

        try:
            lines: list[str] = []
            segments: list[DocumentSegment] = []
            formula_cells = 0
            cached_values = 0

            for sheet_name in formulas.sheetnames:
                formula_sheet = formulas[sheet_name]
                value_sheet = values[sheet_name]

                lines.append(f"# {sheet_name}")

                for position, (formula_row, value_row) in enumerate(
                    zip(
                        formula_sheet.iter_rows(),
                        value_sheet.iter_rows(),
                    ),
                    start=1,
                ):

                    row_number = next(
                        (
                            cell.row
                            for cell in formula_row
                            if getattr(cell, "row", None) is not None
                        ),
                        position,
                    )

                    rendered: list[str] = []

                    for formula_cell, value_cell in zip(formula_row, value_row):
                        formula = self._cell_text(
                            getattr(formula_cell, "value", None)
                        )
                        cached = self._cell_text(
                            getattr(value_cell, "value", None)
                        )

                        # A formula cell earns its own segment: it is the thing
                        # a reviewer needs to point at, and its address is the
                        # only way to say which one.
                        if formula.startswith("="):
                            formula_cells += 1
                            if cached:
                                cached_values += 1

                            coordinate = getattr(
                                formula_cell, "coordinate", None
                            )

                            segments.append(
                                DocumentSegment(
                                    index=len(segments),
                                    kind="cell",
                                    locator=(
                                        f"{sheet_name}!{coordinate}"
                                        if coordinate
                                        else f"{sheet_name}!row {row_number}"
                                    ),
                                    text=formula,
                                    value=cached or None,
                                )
                            )

                        # The row reads as what the sheet shows, which is the
                        # cached value where there is one and the formula where
                        # there is not.
                        rendered.append(cached or formula)

                    if not any(cell.strip() for cell in rendered):
                        continue

                    joined = " | ".join(rendered).rstrip(" |")
                    lines.append(joined)
                    segments.append(
                        DocumentSegment(
                            index=len(segments),
                            kind="sheet_row",
                            locator=f"{sheet_name}!{row_number}",
                            text=joined,
                        )
                    )

            return ParsedDocument(
                name=filename,
                file_type="xlsx",
                content="\n".join(lines),
                metadata={
                    "sheet_names": list(formulas.sheetnames),
                    "sheet_count": len(formulas.sheetnames),
                    "formula_cells": formula_cells,
                    "formula_cells_with_cached_value": cached_values,
                    # Said plainly because a reviewer reading a total needs to
                    # know nothing here recalculated it.
                    "formulas_evaluated": False,
                },
                segments=segments,
            )
        finally:
            formulas.close()
            values.close()

    @staticmethod
    def _cell_text(value: object) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @staticmethod
    def _text_blocks(text: str) -> list[DocumentSegment]:
        """Blank-line separated blocks, addressed by the lines they span.

        Blocks rather than lines because a paragraph is the smallest thing
        worth citing, and one segment per line would bury a short document
        under hundreds of anchors.
        """
        segments: list[DocumentSegment] = []
        lines = text.splitlines()

        start: int | None = None
        buffer: list[str] = []

        def flush(end_line: int) -> None:
            if start is None or not buffer:
                return
            locator = (
                f"line {start}"
                if start == end_line
                else f"lines {start}-{end_line}"
            )
            segments.append(
                DocumentSegment(
                    index=len(segments),
                    kind="block",
                    locator=locator,
                    text="\n".join(buffer).strip(),
                )
            )

        for line_number, line in enumerate(lines, start=1):
            if line.strip():
                if start is None:
                    start = line_number
                buffer.append(line)
                continue

            flush(line_number - 1)
            start = None
            buffer = []

        flush(len(lines))

        return segments

    def _decode_text(self, data: bytes) -> str:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("utf-8-sig")
