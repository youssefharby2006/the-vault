"""Turn an attached file into markdown, using the parser the Vault already has.

`documents.DocumentParser` does the extraction for the binary formats (PDF,
DOCX, XLSX) and for TXT and CSV; this is the trust boundary in front of it.
The upload endpoint hands that parser a file a person chose and watched
arrive. This connector hands it bytes a SaaS returned for a URL, with nobody
looking, so three checks sit in between:

Trust the bytes, not the filename. `extension` comes from a name somebody typed,
and a PDF parser is a well-known attack surface. The magic number is checked
first for every format that has one.

Empty is a failure, not a document. A scanned PDF with no text layer parses
cleanly and yields nothing. `DocumentParser` returns that as a valid
ParsedDocument with empty content, which is right for an upload the user can see
the result of, and wrong here: indexed, it costs a retrievable, citable chunk
that says nothing.

Nothing escapes. pypdf and python-docx raise a wide range of types on a
malformed file, and none of them should reach a poll loop with other tasks to
finish.

Text-shaped formats decode in `documents.text`, which `/attachment` reads
through as well, so one place decides what counts as text. What is added here
is what indexing needs and reading does not: a fence with a language tag around
code and data so the chunker keeps a block whole, and a document's own headings
pushed one level down so the task name stays the page's only `#`.

Word and PDF files are read for their structure too, by `clickup.word` and
`clickup.pdf`, so the page the poll stores has the shape of a corpus page:
`##` headings under the task's `#`, `* ` and `1. ` lists, pipe tables where
they stand, fenced code. The shared parser stays as the fallback: when the
structured reader raises, the flat text it produces is what gets indexed, and
the log says so. Since 2026-09-08.
"""

from __future__ import annotations

import logging
import re


from clickup import config
from clickup import pdf as pdf_reader
from clickup import word as word_reader
from documents import text as text_reader
from documents.parser import DocumentParser
from documents.text import HTML_TYPES, TEXT_TYPES, UnreadableDocument

log = logging.getLogger(__name__)

# Formats with a recognisable header. A format absent from this map is accepted
# on its extension alone, which is the right call for txt and csv: they have no
# magic number, and neither one drives a parser worth attacking.
# Every Word extension that is an Open XML package: a document, a
# macro-enabled document, and the two template forms. All four are the same zip
# with the same `word/document.xml`, so one reader covers them and the shared
# parser is handed a `.docx` name when it is the fallback. The Word 97-2003
# `.doc` is an OLE compound file, a different format with no reader here, and
# `.rtf` and `.odt` are different again: all three are refused and counted.
WORD_EXTENSIONS: frozenset[str] = frozenset({"docx", "docm", "dotx", "dotm"})

MAGIC_NUMBERS: dict[str, bytes] = {
    "pdf": b"%PDF-",
    "xlsx": b"PK\x03\x04",  # a zip container
    **dict.fromkeys(WORD_EXTENSIONS, b"PK\x03\x04"),  # the same container
}

_parser = DocumentParser()


def supported_extensions() -> frozenset[str]:
    """Every format this connector can read, without the leading dots.

    The shared parser's formats are derived rather than restated, so adding a
    format there does not leave this connector quietly rejecting it. The
    text-shaped formats are this module's own.
    """
    return (
        frozenset(extension.lstrip(".").lower() for extension in _parser.SUPPORTED_EXTENSIONS)
        | WORD_EXTENSIONS
        | frozenset(TEXT_TYPES)
        | HTML_TYPES
    )


def is_text_type(extension: str) -> bool:
    extension = extension.lstrip(".").lower()
    return extension in TEXT_TYPES or extension in HTML_TYPES


_HEADING = re.compile(r"^(#{1,6}) ", re.MULTILINE)


def _demote_headings(markdown: str) -> str:
    """Every heading one level down when the document has a `#` of its own.

    The page's `#` is the task name, written by the context header, and a
    corpus page has exactly one. A README that starts with `# Title` keeps its
    hierarchy, one level under the task; a document that already starts at
    `##` is left alone. Fenced code is skipped: a `#` comment in a shell block
    is not a heading.
    """
    if not re.search(r"^# ", markdown, re.MULTILINE):
        return markdown
    out: list[str] = []
    in_fence = False
    for line in markdown.split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            match = _HEADING.match(line)
            if match and len(match.group(1)) < 6:
                line = "#" + line
        out.append(line)
    return "\n".join(out)


def read_text_type(data: bytes, extension: str) -> str:
    """A text-shaped file as it will be indexed.

    `documents.text` gets the characters out; what happens after is this
    module's business. Code and data go inside a fence with a language tag so
    the chunker keeps the block whole, and Markdown or HTML that carries its
    own `#` is pushed one level down, because the task name is the page's `#`
    and a corpus page has exactly one.
    """
    extension = extension.lstrip(".").lower()
    if not is_text_type(extension):
        raise UnreadableDocument(f"no text reader for .{extension}")

    content = text_reader.read(data, extension)
    language = TEXT_TYPES.get(extension)

    if language is None:
        return content

    # A fence longer than any the content carries, so a code file that itself
    # contains ``` still closes where this one says it does.
    fence = "```"
    while fence in content:
        fence += "`"
    return f"{fence}{language}\n{content}\n{fence}"


STRUCTURED_READERS = {
    "pdf": pdf_reader.pdf_to_markdown,
    **dict.fromkeys(WORD_EXTENSIONS, word_reader.word_to_markdown),
}


def _structured(data: bytes, extension: str, name: str) -> str:
    """Markdown with the document's structure, or "" when the reader failed.

    Empty rather than raising so the caller can fall back to the flat parser: a
    document that indexed yesterday must still index today, and the warning
    here is what says it indexed flatter than it should have.
    """
    reader = STRUCTURED_READERS.get(extension)
    if reader is None:
        return ""
    try:
        return (reader(data) or "").strip()
    except Exception as err:  # noqa: BLE001 - python-docx and pypdf raise anything
        log.warning(
            "structured read of %s failed (%s: %s); indexing the flat text instead",
            name,
            type(err).__name__,
            err,
        )
        return ""


def to_markdown(data: bytes, extension: str, *, filename: str | None = None) -> str:
    """Parse `data` as `extension`. Raises UnreadableDocument on anything else.

    Raising rather than returning None on purpose: every caller has to decide
    what to do about a document it cannot read, and the reason belongs in the log
    line that records the skip.
    """
    extension = extension.lstrip(".").lower()

    if not data:
        raise UnreadableDocument("empty download")

    if extension not in supported_extensions():
        raise UnreadableDocument(f"no reader for .{extension}")

    if is_text_type(extension):
        content = read_text_type(data, extension)
    else:
        expected = MAGIC_NUMBERS.get(extension)
        if expected is not None and not data.startswith(expected):
            raise UnreadableDocument(
                f"content is not a .{extension}: header does not match"
            )

        # DocumentParser reads the format off the filename's suffix, so the name
        # it is given has to carry the extension the bytes were just verified
        # against, not whatever the attachment happened to be called. A Word
        # variant is handed `.docx`, the one Open XML suffix that parser knows.
        name = filename or "attachment"
        if not name.lower().endswith(f".{extension}"):
            name = f"{name}.{extension}"

        content = _structured(data, extension, name)
        if not content:
            fallback = "docx" if extension in WORD_EXTENSIONS else extension
            fallback_name = re.sub(r"\.[^.]+$", "", name) + f".{fallback}"
            try:
                parsed = _parser.parse(fallback_name, data)
            except ValueError as err:
                raise UnreadableDocument(str(err)) from err
            except Exception as err:
                raise UnreadableDocument(f"could not read .{extension}: {err}") from err
            content = (parsed.content or "").strip()

        if not content:
            # Empty is a failure regardless of the floor: there is nothing to
            # chunk, and a document with no text cannot be indexed at any setting.
            raise UnreadableDocument(
                "parsed to no text at all (a scanned document with no text layer "
                "looks like this)"
            )

    # Last, and to everything: a .txt written in Markdown carries its own `#`
    # just as a .md does, and it reaches here through the parser rather than
    # through read_text_type. Applied to a document that has no top-level
    # heading, which is every Word file and every PDF, it does nothing.
    content = _demote_headings(content)

    floor = config.MIN_PARSED_CHARS
    if floor and len(content) < floor:
        raise UnreadableDocument(
            f"parsed to {len(content)} characters, below the {floor} minimum"
        )

    return content
