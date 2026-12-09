"""PDFs come out as Markdown with the structure their layout gives away."""

from __future__ import annotations

import logging

import pytest

from clickup import readers
from clickup.pdf import pdf_to_markdown
from clickup.readers import UnreadableDocument, to_markdown

Item = tuple  # (size, x, y, text) or (size, x, y, text, bold)


def pdf_bytes(pages: list[list[Item]]) -> bytes:
    """A minimal PDF: Helvetica and Helvetica-Bold, one content stream per page.

    Written by hand because nothing in the environment writes text into a PDF.
    Each item is placed with `Td` at an absolute position, which is what pypdf's
    visitor reports back as the text matrix.
    """
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    page_ids = [5 + 2 * index for index in range(len(pages))]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    for page in pages:
        operations = []
        for item in page:
            size, x, y, text = item[:4]
            bold = bool(item[4]) if len(item) > 4 else False
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            font = "F2" if bold else "F1"
            operations.append(f"BT /{font} {size} Tf {x} {y} Td ({escaped}) Tj ET")
        stream = "\n".join(operations).encode("cp1252")
        content_id = len(objects) + 2
        add(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode()
        )
        add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def body_lines(start_y: float, texts: list[str], size: float = 11, step: float = 14) -> list[Item]:
    return [(size, 72, start_y - index * step, text) for index, text in enumerate(texts)]


class TestHeadings:
    def test_larger_short_lines_are_headings_by_size(self):
        page = [(24, 72, 700, "Sales Playbook"), (16, 72, 660, "The lead journey")]
        page += body_lines(630, ["Leads arrive from forms and are qualified", "by the sales team."])

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out.startswith("## Sales Playbook\n\n### The lead journey\n\n")

    def test_a_heading_that_wrapped_is_one_heading(self):
        page = [(24, 72, 700, "Managing Prospects"), (24, 72, 672, "and Deals in HubSpot")]
        page += body_lines(630, ["Body text that is longer than the headings above it."] * 3)

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out.startswith("## Managing Prospects and Deals in HubSpot\n\n")

    def test_bold_is_a_heading_only_when_size_is_not_used(self):
        plain = body_lines(700, ["Body sentence number one is here.", "Body sentence number two is here."])
        page = [(11, 72, 740, "Master Services Agreement", True)] + plain

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out.startswith("### Master Services Agreement\n\n")

        with_sizes = [(20, 72, 760, "Book a Call")] + page
        out = pdf_to_markdown(pdf_bytes([with_sizes]))

        assert "## Book a Call" in out
        assert "### Master Services Agreement" not in out
        assert "Master Services Agreement" in out


class TestParagraphs:
    def test_wrapped_lines_join_and_a_gap_starts_a_new_paragraph(self):
        page = body_lines(700, ["The first paragraph wraps onto", "a second line here."])
        page += body_lines(640, ["The second paragraph starts after", "a visible gap."])

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out == (
            "The first paragraph wraps onto a second line here.\n\n"
            "The second paragraph starts after a visible gap."
        )

    def test_a_short_sentence_end_closes_the_paragraph(self):
        page = body_lines(
            700,
            [
                "This paragraph runs to the full width of the page and then wraps",
                "and ends here.",
                "This is a new paragraph although the gap is the usual one.",
            ],
        )

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out.count("\n\n") == 1
        assert out.endswith("\n\nThis is a new paragraph although the gap is the usual one.")

    def test_a_hyphen_at_the_line_end_joins_and_keeps_its_hyphen(self):
        page = body_lines(700, ["The QA environment is named (auto-", "cleanup) for a reason."])

        assert pdf_to_markdown(pdf_bytes([page])) == "The QA environment is named (auto-cleanup) for a reason."

    def test_a_paragraph_continues_onto_the_next_page(self):
        first = body_lines(120, ["This sentence starts on the first page and", "keeps going"])
        second = body_lines(700, ["on the second page without a break."])

        assert pdf_to_markdown(pdf_bytes([first, second])) == (
            "This sentence starts on the first page and keeps going on the second page without a break."
        )

    def test_letter_spaced_titles_collapse(self):
        page = [(13, 72, 700, "S A L E S  P R O C E S S  P L A Y B O O K")]
        page += body_lines(660, ["Body text sits under the title on this page."] * 2)

        assert pdf_to_markdown(pdf_bytes([page])).startswith("SALES PROCESS PLAYBOOK")


class TestLists:
    def test_bullets_take_the_corpus_marker_and_numbers_stay(self):
        page = body_lines(700, ["• First point", "• Second point", "1. Step one", "2. Step two"])

        out = pdf_to_markdown(pdf_bytes([page]))

        assert out == "* First point\n\n* Second point\n\n1. Step one\n\n2. Step two"


class TestRunningLines:
    def test_repeated_edge_lines_and_page_numbers_are_dropped(self):
        def page(number: int, text: str) -> list[Item]:
            return [
                (9, 72, 770, "Acme Corp - Sales Playbook 2026"),
                *body_lines(700, [f"{text} runs across the full width of the page and then", "ends here."]),
                (9, 72, 30, "Confidential - internal use only"),
                (9, 300, 30, f"Page {number} of 3"),
            ]

        out = pdf_to_markdown(pdf_bytes([page(1, "Page one"), page(2, "Page two"), page(3, "Page three")]))

        assert out == "\n\n".join(
            f"{text} runs across the full width of the page and then ends here."
            for text in ("Page one", "Page two", "Page three")
        )

    def test_a_number_on_its_own_line_mid_page_is_body_text(self):
        """A date, a year heading or a figure is only digits and slashes, and
        was dropped as a page number wherever it stood. Only the edges carry
        page numbers, and a one-page document only a labelled one."""
        page = [(24, 72, 740, "Audit Report")]
        page += body_lines(700, ["The audit was signed on the date below."])
        page += [(11, 72, 600, "12/05/2026"), (16, 72, 500, "2025"), (11, 72, 400, "1200")]
        page += body_lines(300, ["The closing line of the report sits here."])
        page += [(9, 300, 30, "Page 1 of 1")]

        out = pdf_to_markdown(pdf_bytes([page]))

        assert "12/05/2026" in out and "### 2025" in out and "1200" in out
        assert "Page 1 of 1" not in out

    def test_a_number_mid_page_survives_in_a_longer_document_too(self):
        first = body_lines(700, ["Page one carries the opening of the report."])
        first += [(9, 300, 30, "1")]
        second = body_lines(700, ["Page two carries the totals."])
        second += [(11, 72, 400, "2025"), (11, 72, 380, "12/05/2026"), (9, 300, 30, "2")]

        out = pdf_to_markdown(pdf_bytes([first, second]))

        assert "2025" in out and "12/05/2026" in out
        assert not {"1", "2"} & {block.strip() for block in out.split("\n\n")}, "page numbers go"

    def test_an_edge_line_on_one_page_only_is_kept(self):
        first = [(9, 72, 770, "Draft for review"), *body_lines(700, ["Body of page one."])]
        second = body_lines(700, ["Body of page two."])

        out = pdf_to_markdown(pdf_bytes([first, second]))

        assert "Draft for review" in out


class TestThroughTheReader:
    def test_to_markdown_uses_the_structured_reader(self):
        page = [(24, 72, 700, "Playbook")] + body_lines(660, ["word " * 60])

        assert to_markdown(pdf_bytes([page]), "pdf").startswith("## Playbook")

    def test_a_failing_structured_read_falls_back_to_flat_text(self, monkeypatch, caplog):
        def explode(data):
            raise ValueError("font table is broken")

        monkeypatch.setitem(readers.STRUCTURED_READERS, "pdf", explode)
        page = [(24, 72, 700, "Playbook")] + body_lines(660, ["word " * 60])

        with caplog.at_level(logging.WARNING):
            out = to_markdown(pdf_bytes([page]), "pdf", filename="playbook.pdf")

        assert out.startswith("Playbook")
        assert "structured read of playbook.pdf failed" in caplog.text

    def test_a_pdf_with_no_text_is_still_refused(self):
        with pytest.raises(UnreadableDocument, match="no text at all"):
            to_markdown(pdf_bytes([[]]), "pdf")
