"""One reader gets the text out, for the local model to read.

`/attachment` opens a file and asks Ollama about it. Nothing here is chunked or
indexed, so what is tested is only this: does the text come out, does it come
out whole, and does a file that cannot be read say so instead of returning
something plausible and wrong.
"""

from __future__ import annotations

import io
import zipfile
from email.message import EmailMessage

import pytest
from openpyxl import Workbook

from documents import reader
from documents.text import UnreadableDocument

DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"


# ---------------------------------------------------------------- builders


PRESENTATION = "http://schemas.openxmlformats.org/presentationml/2006/main"
PACKAGE_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def pptx_bytes(
    slides: list[list[str]],
    notes: dict[int, str] | None = None,
    *,
    order: list[int] | None = None,
    with_presentation: bool = True,
) -> bytes:
    """A .pptx built the way PowerPoint builds one.

    The relationships are the point. Notes parts are numbered on their own, so
    a deck where only slide 2 is annotated holds `notesSlide1.xml`, and the
    link between them lives in the slide's rels. Slide order lives in
    `presentation.xml`, not in the part names, so `order` can put them in a
    different sequence from their numbers.
    """

    def part(lines: list[str]) -> bytes:
        paragraphs = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in lines)
        return (
            f'<?xml version="1.0"?><p:sld xmlns:a="{DRAWING}" xmlns:p="{PRESENTATION}">'
            f"<p:cSld><p:spTree>{paragraphs}</p:spTree></p:cSld></p:sld>"
        ).encode()

    def rels(entries: list[tuple[str, str, str]]) -> bytes:
        body = "".join(
            f'<Relationship Id="{rid}" Type="{kind}" Target="{target}"/>'
            for rid, kind, target in entries
        )
        return f'<?xml version="1.0"?><Relationships xmlns="{PACKAGE_RELS}">{body}</Relationships>'.encode()

    notes = notes or {}
    running = order or list(range(1, len(slides) + 1))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")

        # Notes parts are numbered in the order they were created, which is why
        # notesSlide1 need not belong to slide 1.
        notes_part_of = {
            slide: index for index, slide in enumerate(sorted(notes), start=1)
        }

        for number, lines in enumerate(slides, start=1):
            package.writestr(f"ppt/slides/slide{number}.xml", part(lines))
            entries = []
            if number in notes:
                which = notes_part_of[number]
                package.writestr(f"ppt/notesSlides/notesSlide{which}.xml", part([notes[number]]))
                entries.append(
                    ("rId1", f"{DOC_RELS}/notesSlide", f"../notesSlides/notesSlide{which}.xml")
                )
            package.writestr(f"ppt/slides/_rels/slide{number}.xml.rels", rels(entries))

        if with_presentation:
            ids = "".join(
                f'<p:sldId id="{256 + position}" r:id="rId{position + 1}"/>'
                for position, _ in enumerate(running)
            )
            package.writestr(
                "ppt/presentation.xml",
                f'<?xml version="1.0"?><p:presentation xmlns:p="{PRESENTATION}" '
                f'xmlns:r="{DOC_RELS}"><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>'.encode(),
            )
            package.writestr(
                "ppt/_rels/presentation.xml.rels",
                rels([
                    (f"rId{position + 1}", f"{DOC_RELS}/slide", f"slides/slide{number}.xml")
                    for position, number in enumerate(running)
                ]),
            )
    return buffer.getvalue()


def eml_bytes(
    *, subject="Quarterly update", body="The numbers are in.", html=None, attachments=()
) -> bytes:
    message = EmailMessage()
    message["From"] = "sender@example.com"
    message["To"] = "consultant@example.com"
    message["Date"] = "Mon, 1 Sep 2026 09:00:00 +0000"
    message["Subject"] = subject
    message["Received"] = "from mail.example.com by mx.example.com"
    if html is not None:
        message.set_content(html, subtype="html")
    else:
        message.set_content(body)
    for name in attachments:
        message.add_attachment(
            b"x" * 10, maintype="application", subtype="octet-stream", filename=name
        )
    return message.as_bytes()


def rtf_bytes(body: str) -> bytes:
    return (
        r"{\rtf1\ansi\deff0{\fonttbl{\f0 Calibri;}}"
        r"{\colortbl ;\red0\green0\blue255;}"
        r"\viewkind4\uc1\pard " + body + "}"
    ).encode("cp1252")


def xlsx_bytes(rows: list[list[object]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ------------------------------------------------------------------ slides


class TestSlides:
    def test_every_slide_comes_out_in_order_with_its_own_segment(self):
        data = pptx_bytes([["Referral Engine"], ["Three sources"], ["Next steps"]])

        parsed = reader.read(data, "pptx", name="deck.pptx")

        assert parsed.file_type == "pptx"
        assert parsed.content.index("Referral Engine") < parsed.content.index("Three sources")
        assert "## Slide 1" in parsed.content and "## Slide 3" in parsed.content
        assert [segment.locator for segment in parsed.segments] == [
            "slide 1",
            "slide 2",
            "slide 3",
        ]

    def test_slide_ten_does_not_sort_before_slide_two(self):
        """The zip lists parts as strings; slide order is numeric."""
        data = pptx_bytes([[f"Point {number}"] for number in range(1, 12)])

        parsed = reader.read(data, "pptx")

        assert parsed.content.index("Point 2") < parsed.content.index("Point 10")

    def test_speaker_notes_are_kept_and_marked(self):
        data = pptx_bytes([["The slide text"]], notes={1: "Say this out loud"})

        parsed = reader.read(data, "pptx")

        assert "The slide text" in parsed.content
        assert "Notes: Say this out loud" in parsed.content

    def test_notes_follow_the_relationship_not_the_part_number(self):
        """Only slides 2 and 4 are annotated, so the parts are notesSlide1 and
        notesSlide2. Matching on the number put them on slides 1 and 2."""
        data = pptx_bytes(
            [["One"], ["Two"], ["Three"], ["Four"]],
            notes={2: "belongs to two", 4: "belongs to four"},
        )

        parsed = reader.read(data, "pptx")
        by_slide = dict(zip((s.locator for s in parsed.segments), (s.text for s in parsed.segments)))

        assert "Notes:" not in by_slide["slide 1"]
        assert "Notes: belongs to two" in by_slide["slide 2"]
        assert "Notes:" not in by_slide["slide 3"]
        assert "Notes: belongs to four" in by_slide["slide 4"]
        assert parsed.metadata["slides_with_notes"] == 2

    def test_the_running_order_beats_the_part_numbers(self):
        """A reordered deck keeps its part names and changes presentation.xml."""
        data = pptx_bytes([["First written"], ["Second written"]], order=[2, 1])

        parsed = reader.read(data, "pptx")

        assert parsed.content.index("Second written") < parsed.content.index("First written")

    def test_a_package_with_no_presentation_part_falls_back_to_the_numbers(self):
        data = pptx_bytes([["One"], ["Two"]], with_presentation=False)

        parsed = reader.read(data, "pptx")

        assert parsed.content.index("One") < parsed.content.index("Two")

    def test_an_empty_slide_is_left_out_but_still_counted(self):
        data = pptx_bytes([["Only slide with words"], []])

        parsed = reader.read(data, "pptx")

        assert len(parsed.segments) == 1
        assert parsed.metadata["slide_count"] == 2

    def test_a_deck_with_no_slides_is_refused(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as package:
            package.writestr("[Content_Types].xml", "<Types/>")

        with pytest.raises(UnreadableDocument, match="no slides"):
            reader.read(buffer.getvalue(), "pptx")


# -------------------------------------------------------------------- mail


class TestMail:
    def test_the_headers_a_person_reads_plus_the_body(self):
        parsed = reader.read(eml_bytes(), "eml", name="fwd.eml")

        assert parsed.file_type == "eml"
        assert "From: sender@example.com" in parsed.content
        assert "Subject: Quarterly update" in parsed.content
        assert "The numbers are in." in parsed.content
        assert "Received:" not in parsed.content, "routing headers are noise"

    def test_headers_and_body_are_separate_segments(self):
        parsed = reader.read(eml_bytes(), "eml")

        assert [segment.kind for segment in parsed.segments] == ["headers", "body"]

    def test_an_html_only_message_is_reduced_to_its_text(self):
        html = "<html><body><h1>Renewal</h1><p>Your plan expires soon.</p></body></html>"

        parsed = reader.read(eml_bytes(html=html), "eml")

        assert "Your plan expires soon." in parsed.content
        assert "<p>" not in parsed.content

    def test_attached_files_are_named_not_opened(self):
        """A file inside a message is a document of its own."""
        parsed = reader.read(eml_bytes(attachments=["contract.pdf"]), "eml")

        assert "Attached files: contract.pdf" in parsed.content
        assert parsed.metadata["attachment_count"] == 1
        assert parsed.segments[-1].kind == "attachments"


# --------------------------------------------------------------------- rtf


class TestRtf:
    def test_the_words_survive_and_the_control_words_do_not(self):
        data = rtf_bytes(r"\b\fs32 Validation Report\b0\fs22\par The webhook is live.\par")

        parsed = reader.read(data, "rtf", name="report.rtf")

        assert "Validation Report" in parsed.content
        assert "The webhook is live." in parsed.content
        assert "\\" not in parsed.content and "fs32" not in parsed.content

    def test_an_escaped_character_becomes_the_character(self):
        parsed = reader.read(rtf_bytes(r"Caf\'e9 opened\par"), "rtf")

        assert "Café opened" in parsed.content

    def test_a_unicode_escape_becomes_the_character(self):
        """RTF writes anything outside the code page as a numeric escape."""
        parsed = reader.read(rtf_bytes(r"price \u8364?100\par"), "rtf")

        assert "€100" in parsed.content

    def test_the_font_table_does_not_reach_the_text(self):
        parsed = reader.read(rtf_bytes(r"Body text here\par"), "rtf")

        assert "Calibri" not in parsed.content and "red0" not in parsed.content

    def test_something_that_is_not_rtf_is_refused(self):
        with pytest.raises(UnreadableDocument, match="not RTF"):
            reader.read(b"just some words, no header at all", "rtf")


# -------------------------------------------------------------- dispatching


class TestTheOneReader:
    def test_it_reads_the_formats_the_attachment_table_holds(self):
        assert {"xlsx", "csv", "md", "json", "py", "html", "pptx", "eml", "rtf"} <= reader.supported()

    def test_binary_formats_are_out_by_ruling(self):
        for extension in ("png", "jpg", "webm", "mp4", "doc"):
            assert not reader.handles(extension)

    def test_a_spreadsheet_keeps_its_cells_and_their_addresses(self):
        data = xlsx_bytes([["Region", "Deals"], ["Gulf", 42]])

        parsed = reader.read(data, "xlsx", name="tracker.xlsx")

        assert "Gulf" in parsed.content and "42" in parsed.content
        assert any("!" in segment.locator for segment in parsed.segments)

    def test_an_unreadable_type_names_what_it_could_read_instead(self):
        with pytest.raises(UnreadableDocument, match="readable types are"):
            reader.read(b"\x89PNG\r\n", "png")

    def test_nothing_is_read_on_the_filename_alone(self):
        """A sign-in page served for a .pdf link is the real case."""
        with pytest.raises(UnreadableDocument, match="not a real .pdf"):
            reader.read(b"<html>Sign in</html>" + b"x" * 400, "pdf")

    def test_an_open_xml_extension_is_checked_against_the_zip_header(self):
        with pytest.raises(UnreadableDocument, match="not a real .pptx"):
            reader.read(b"%PDF-1.7" + b"x" * 400, "pptx")

    def test_an_empty_download_says_so(self):
        with pytest.raises(UnreadableDocument, match="came back empty"):
            reader.read(b"", "txt")

    def test_a_macro_enabled_word_file_reads_as_a_word_file(self):
        import docx

        document = docx.Document()
        document.add_paragraph("The body of a macro-enabled document.")
        buffer = io.BytesIO()
        document.save(buffer)

        parsed = reader.read(buffer.getvalue(), "docm", name="report.docm")

        assert "macro-enabled document" in parsed.content

    def test_a_scanned_pdf_with_no_text_is_refused_rather_than_returned_empty(self):
        from test_clickup_pdf import pdf_bytes

        with pytest.raises(UnreadableDocument, match="no text at all"):
            reader.read(pdf_bytes([[]]), "pdf")
