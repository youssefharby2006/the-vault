"""The one way to get text out of a file, for the local model to read.

`/attachment` opens what a task carries and asks Ollama a question about it.
Nothing there is chunked, embedded or indexed: the file is read, the text goes
into a prompt, the model answers. This module is that read, and it is the only
one. Before it existed the work was split between `documents.parser` for the
office formats and `clickup.readers` for the text-shaped ones, which meant two
places decided what "readable" meant and they had drifted.

What it covers, and who does the work:

    pdf, docx, docm, dotx, dotm, xlsx, csv, txt   documents.parser
    md, json, logs, config, code, html, rtf       documents.text
    pptx                                          documents.slides
    eml                                           documents.mail

Binary formats are out of scope by ruling (2026-09-08): an image needs OCR and
a video needs speech-to-text, both of which are projects rather than readers,
and neither is uploaded to the tasks this reads. Word 97-2003 `.doc` is out for
the same reason, being an OLE container rather than text. `supported()` is the
honest list, and `references.is_referenced_upload` asks it what to record, so a
format arriving here arrives on the reference path too, the day a reader for it
lands.

`documents.parser` is main's file and is called, not changed. The formats it
owns keep their segments and their locators exactly, so a citation into a PDF
still reads `p. 3` and one into a workbook still reads `Sheet1!B14`.
"""

from __future__ import annotations

import logging
from pathlib import Path

from documents import mail, slides, text as text_reader
from documents.model import ParsedDocument
from documents.parser import DocumentParser
from documents.text import UnreadableDocument

log = logging.getLogger(__name__)

# Formats whose first bytes identify them, checked before anything parses them.
# A download is bytes a server returned for a URL with nobody watching, and a
# PDF parser is a well-known attack surface; the filename is somebody's typing.
# Formats absent from this map have no header worth checking: a .txt or a .csv
# is any bytes at all.
MAGIC_NUMBERS: dict[str, bytes] = {
    "pdf": b"%PDF-",
    "zip": b"PK\x03\x04",
}

# Every Open XML package: the same zip, told apart only by what is inside it.
OPEN_XML: dict[str, str] = {
    "docx": "docx",
    "docm": "docx",
    "dotx": "docx",
    "dotm": "docx",
    "xlsx": "xlsx",
    "xlsm": "xlsx",
    "pptx": "pptx",
    "pptm": "pptx",
}

# What documents.parser owns, with the suffix it wants to be handed.
PARSER_TYPES: dict[str, str] = {
    "pdf": ".pdf",
    "csv": ".csv",
    "txt": ".txt",
    "docx": ".docx",
    "docm": ".docx",
    "dotx": ".docx",
    "dotm": ".docx",
    "xlsx": ".xlsx",
    "xlsm": ".xlsx",
}

SLIDE_TYPES: frozenset[str] = frozenset({"pptx", "pptm"})
MAIL_TYPES: frozenset[str] = frozenset({"eml"})

_parser = DocumentParser()


def supported() -> frozenset[str]:
    """Every extension this can read, without the leading dots."""
    return (
        frozenset(PARSER_TYPES)
        | SLIDE_TYPES
        | MAIL_TYPES
        | text_reader.extensions()
    )


def handles(extension: str) -> bool:
    return normalise(extension) in supported()


def normalise(extension: str) -> str:
    return (extension or "").lstrip(".").lower()


def read(data: bytes, extension: str, *, name: str = "attachment") -> ParsedDocument:
    """One file as text. Raises UnreadableDocument with the reason.

    Raising rather than returning None on purpose: every caller has to decide
    what to do about a file it cannot read, and the reason belongs in the line
    that records the skip or in the answer that tells the person why.
    """
    extension = normalise(extension)

    if not data:
        raise UnreadableDocument("came back empty")
    if not handles(extension):
        raise UnreadableDocument(
            f".{extension or '?'} files cannot be read; readable types are "
            + ", ".join(sorted(supported()))
        )

    _check_magic(data, extension)

    if extension in SLIDE_TYPES:
        content, segments, metadata = slides.read(data)
        return ParsedDocument(
            name=name, file_type="pptx", content=content, metadata=metadata, segments=segments
        )

    if extension in MAIL_TYPES:
        content, segments, metadata = mail.read(data)
        return ParsedDocument(
            name=name, file_type="eml", content=content, metadata=metadata, segments=segments
        )

    if text_reader.handles(extension):
        content = text_reader.read(data, extension)
        return ParsedDocument(
            name=name,
            file_type=extension,
            content=content,
            metadata={"character_count": len(content), "line_count": len(content.splitlines())},
            segments=text_reader.blocks(content),
        )

    return _from_parser(data, extension, name)


def _from_parser(data: bytes, extension: str, name: str) -> ParsedDocument:
    """The office formats, through main's parser.

    It reads the format off the filename's suffix, so it is handed the suffix
    the bytes were just checked against rather than whatever the file was
    called. A .docm is handed `.docx`: the package is the same and the macros
    are not text.
    """
    suffix = PARSER_TYPES[extension]
    stem = Path(name).stem or "attachment"

    try:
        parsed = _parser.parse(f"{stem}{suffix}", data)
    except ValueError as err:
        raise UnreadableDocument(str(err)) from err
    except Exception as err:  # noqa: BLE001 - pypdf and python-docx raise anything
        raise UnreadableDocument(f"could not be parsed as .{extension}: {err}") from err

    if not (parsed.content or "").strip():
        raise UnreadableDocument(
            "parsed to no text at all (a scanned document with no text layer "
            "looks like this)"
        )
    return ParsedDocument(
        name=name,
        file_type=parsed.file_type,
        content=parsed.content,
        metadata=parsed.metadata,
        segments=parsed.segments,
    )


def _check_magic(data: bytes, extension: str) -> None:
    """Trust the bytes, not the filename."""
    if extension in OPEN_XML:
        expected = MAGIC_NUMBERS["zip"]
    else:
        expected = MAGIC_NUMBERS.get(extension)

    if expected is not None and not data.startswith(expected):
        raise UnreadableDocument(
            f"is not a real .{extension} file: the header does not match "
            "(a sign-in page, perhaps)"
        )
