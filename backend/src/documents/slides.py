"""A PowerPoint deck as text, one section per slide.

A .pptx is the same zip package a .docx is, and the text of each slide sits in
`ppt/slides/slideN.xml` inside `<a:t>` elements. That is enough to read a deck
without a slide library: the words on the slide, in the order they appear, plus
the speaker notes where there are any.

Neither the order nor the notes can be taken from the part names. PowerPoint
keeps a slide's part name when the deck is reordered and records the running
order in `ppt/presentation.xml`, and it numbers notes parts on their own, so
`notesSlide1.xml` belongs to whichever slide was annotated first, not to slide
one. Both are read through the relationships, which is where the file states
them. The part numbers are the fallback for a package that has no
presentation part, which is what a hand-built fixture usually is.

What is deliberately not attempted: shape positions, grouping, and which text
box is a title. A deck's meaning is carried by its words, and guessing at
layout would invent structure the file does not state.

Each slide is one segment, so a finding can say which slide it came from.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from io import BytesIO
from xml.etree import ElementTree

from documents.model import DocumentSegment
from documents.text import UnreadableDocument

DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
TEXT_TAG = f"{{{DRAWING_NS}}}t"
PARAGRAPH_TAG = f"{{{DRAWING_NS}}}p"
BREAK_TAG = f"{{{DRAWING_NS}}}br"

_SLIDE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")

RELATIONSHIP_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
PRESENTATION_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
DOCUMENT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

RELATIONSHIP_TAG = f"{{{RELATIONSHIP_NS}}}Relationship"
SLIDE_ID_TAG = f"{{{PRESENTATION_NS}}}sldId"
EMBED_ID = f"{{{DOCUMENT_NS}}}id"
NOTES_TYPE = f"{DOCUMENT_NS}/notesSlide"
SLIDE_TYPE = f"{DOCUMENT_NS}/slide"


def read(data: bytes) -> tuple[str, list[DocumentSegment], dict[str, object]]:
    """The deck's text, its per-slide segments, and what was in it."""
    try:
        package = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as err:
        raise UnreadableDocument(f"not a readable .pptx package: {err}") from err

    with package:
        slides = _slide_parts(package)
        if not slides:
            raise UnreadableDocument("the package holds no slides")
        with_notes = 0

        sections: list[str] = []
        segments: list[DocumentSegment] = []

        for number, name in enumerate(slides, start=1):
            lines = _paragraphs(package.read(name))
            notes_part = _notes_part(package, name)
            spoken = _paragraphs(package.read(notes_part)) if notes_part else []
            with_notes += bool(spoken)

            if not lines and not spoken:
                continue

            body = "\n".join(lines)
            if spoken:
                body = f"{body}\n\nNotes: " + "\n".join(spoken) if body else "Notes: " + "\n".join(spoken)

            sections.append(f"## Slide {number}\n\n{body}")
            segments.append(
                DocumentSegment(
                    index=len(segments),
                    kind="slide",
                    locator=f"slide {number}",
                    text=body,
                )
            )

    return (
        "\n\n".join(sections),
        segments,
        {
            "slide_count": len(slides),
            "slides_with_text": len(segments),
            "slides_with_notes": with_notes,
        },
    )


def _relationships(package: zipfile.ZipFile, part: str) -> list[tuple[str, str, str]]:
    """(id, type, resolved target) for one part, or nothing when it has no rels."""
    folder, _, name = part.rpartition("/")
    rels_part = f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"
    try:
        xml = package.read(rels_part)
    except KeyError:
        return []
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return []

    found: list[tuple[str, str, str]] = []
    for node in root.iter(RELATIONSHIP_TAG):
        target = node.get("Target") or ""
        if not target or node.get("TargetMode") == "External":
            continue
        resolved = posixpath.normpath(posixpath.join(folder, target)) if folder else target
        found.append((node.get("Id") or "", node.get("Type") or "", resolved))
    return found


def _slide_parts(package: zipfile.ZipFile) -> list[str]:
    """Slide parts in the order the deck runs.

    From `presentation.xml` where there is one, because a reordered deck keeps
    its part names and only the running order changes. Numeric order is the
    fallback, and is what an unusual or hand-built package gets.
    """
    names = set(package.namelist())
    try:
        root = ElementTree.fromstring(package.read("ppt/presentation.xml"))
    except (KeyError, ElementTree.ParseError):
        root = None

    if root is not None:
        by_id = {
            identifier: target
            for identifier, kind, target in _relationships(package, "ppt/presentation.xml")
            if kind == SLIDE_TYPE
        }
        ordered = [
            by_id[node.get(EMBED_ID)]
            for node in root.iter(SLIDE_ID_TAG)
            if by_id.get(node.get(EMBED_ID)) in names
        ]
        if ordered:
            return ordered

    numbered = [
        (int(match.group(1)), name)
        for name in names
        if (match := _SLIDE.match(name))
    ]
    return [name for _, name in sorted(numbered)]


def _notes_part(package: zipfile.ZipFile, slide_part: str) -> str:
    """The notes belonging to this slide, by relationship rather than by number."""
    for _, kind, target in _relationships(package, slide_part):
        if kind == NOTES_TYPE and target in package.namelist():
            return target
    return ""


def _paragraphs(xml: bytes) -> list[str]:
    """One line per drawing paragraph, which is what a reader sees as a line."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return []

    lines: list[str] = []
    for paragraph in root.iter(PARAGRAPH_TAG):
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag == TEXT_TAG and node.text:
                parts.append(node.text)
            elif node.tag == BREAK_TAG:
                parts.append("\n")
        line = "".join(parts).strip()
        if line:
            lines.extend(part.strip() for part in line.split("\n") if part.strip())
    return lines
