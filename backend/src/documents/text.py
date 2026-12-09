"""Text-shaped files, and the two markup formats that decode as text.

Everything here arrives as bytes that are already characters: Markdown, JSON,
logs, config, code, HTML and RTF. There is nothing to decode from a binary
container, so the work is deciding what counts as text at all, and stripping
the markup off the two formats that carry it.

The point of this module, and of the package it sits in, is one job: get the
text out so the local model can read it. It does not chunk, embed, or index.

Refusing is a real outcome. Bytes with a NUL in them are not text whatever the
filename says, and neither is anything that will not decode as UTF-8. Both come
back as UnreadableDocument with the reason, because a caller that indexed
mojibake would be worse off than one that skipped the file.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

import trafilatura
from trafilatura.settings import use_config

from documents.model import DocumentSegment

# Extensions read as plain text, with nothing stripped. The value is the
# language a fence would carry when one is wanted; this module does not add
# fences, and `clickup.readers` uses the map when it prepares a page for the
# index.
TEXT_TYPES: dict[str, str | None] = {
    "md": None,
    "markdown": None,
    "mdx": None,
    "log": "",
    "json": "json",
    "jsonl": "json",
    "yaml": "yaml",
    "yml": "yaml",
    "toml": "toml",
    "ini": "ini",
    "xml": "xml",
    "py": "python",
    "js": "javascript",
    "jsx": "jsx",
    "ts": "typescript",
    "tsx": "tsx",
    "go": "go",
    "rs": "rust",
    "java": "java",
    "kt": "kotlin",
    "rb": "ruby",
    "php": "php",
    "c": "c",
    "h": "c",
    "cpp": "cpp",
    "cs": "csharp",
    "swift": "swift",
    "sql": "sql",
    "sh": "bash",
    "bash": "bash",
    "ps1": "powershell",
    "css": "css",
    "scss": "scss",
}

HTML_TYPES: frozenset[str] = frozenset({"html", "htm"})
RTF_TYPES: frozenset[str] = frozenset({"rtf"})

# trafilatura refuses its own structured extraction under 250 characters and
# falls back to stripping every tag, which turned a short page into one line.
# These are files somebody attached, not a crawl: anything with text in it is
# wanted.
_HTML_CONFIG = use_config()
_HTML_CONFIG.set("DEFAULT", "MIN_EXTRACTED_SIZE", "1")
_HTML_CONFIG.set("DEFAULT", "MIN_OUTPUT_SIZE", "1")


class UnreadableDocument(Exception):
    """The bytes are not something this can turn into usable text."""


def extensions() -> frozenset[str]:
    return frozenset(TEXT_TYPES) | HTML_TYPES | RTF_TYPES


def handles(extension: str) -> bool:
    return extension.lstrip(".").lower() in extensions()


def decode(data: bytes, extension: str = "") -> str:
    """Bytes as text, or UnreadableDocument saying why not."""
    if b"\x00" in data[:8192]:
        raise UnreadableDocument(
            f"content is not text (binary bytes in a .{extension or '?'})"
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise UnreadableDocument(f"content is not UTF-8 text ({err})") from err

    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise UnreadableDocument("empty file")
    return text


def read(data: bytes, extension: str) -> str:
    """The file's text. Markup formats come back with the markup gone."""
    extension = extension.lstrip(".").lower()
    if not handles(extension):
        raise UnreadableDocument(f"no text reader for .{extension}")

    if extension in RTF_TYPES:
        return _from_rtf(data)

    text = decode(data, extension)
    if extension in HTML_TYPES:
        return _from_html(text)
    return text


def blocks(text: str) -> list[DocumentSegment]:
    """Blank-line separated blocks, addressed by the lines they span.

    The same shape `DocumentParser` gives a .txt, so a citation into a
    Markdown file reads like a citation into a text file.
    """
    segments: list[DocumentSegment] = []
    lines = text.splitlines()
    start: int | None = None
    buffer: list[str] = []

    def flush(end: int) -> None:
        if start is None or not buffer:
            return
        locator = f"line {start}" if start == end else f"lines {start}-{end}"
        segments.append(
            DocumentSegment(
                index=len(segments),
                kind="block",
                locator=locator,
                text="\n".join(buffer).strip(),
            )
        )

    for number, line in enumerate(lines, start=1):
        if line.strip():
            if start is None:
                start = number
            buffer.append(line)
            continue
        flush(number - 1)
        start, buffer = None, []

    flush(len(lines))
    return segments


# ------------------------------------------------------------------- html


class _TagStripper(HTMLParser):
    """The text of a page, for pages too small for trafilatura's heuristics."""

    SKIP = {"script", "style", "noscript", "template"}
    BREAK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):  # noqa: D102
        if tag in self.SKIP:
            self._skipping += 1

    def handle_endtag(self, tag):  # noqa: D102
        if tag in self.SKIP and self._skipping:
            self._skipping -= 1
        if tag in self.BREAK:
            self.parts.append("\n")

    def handle_data(self, data):  # noqa: D102
        if not self._skipping:
            self.parts.append(data)


def _from_html(html: str) -> str:
    """The article, with its headings, lists, tables and links kept.

    Kept rather than flattened because a heading tells the reader what the
    paragraph under it is about, and a table read as a run of words gives the
    wrong answer about which value sits in which column.
    """
    extracted = (
        trafilatura.extract(
            html,
            output_format="markdown",
            include_tables=True,
            include_links=True,
            include_formatting=True,
            include_comments=False,
            config=_HTML_CONFIG,
        )
        or ""
    ).strip()

    if extracted:
        extracted = re.sub(r"^(\s*)- ", r"\1* ", extracted, flags=re.MULTILINE)
        extracted = "\n".join(_table_line(line) for line in extracted.split("\n"))
        return extracted

    stripped = _TagStripper()
    stripped.feed(html)
    text = re.sub(r"\n\s*\n+", "\n\n", "".join(stripped.parts)).strip()
    if not text:
        raise UnreadableDocument("no readable text in the HTML")
    return text


_DASH_LINE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")


def _table_line(line: str) -> str:
    if not line.startswith("|"):
        return line
    line = line.rstrip()
    if _DASH_LINE.match(line):
        return "|" + " --- |" * (line.count("|") - 1)
    return line


# -------------------------------------------------------------------- rtf


_RTF_DESTINATIONS = re.compile(
    r"\\\*\\[a-zA-Z]+(?:[^{}]|\{[^{}]*\})*", re.S
)
_RTF_TABLES = re.compile(
    r"\{\\(?:fonttbl|colortbl|stylesheet|listtable|listoverridetable|info|"
    r"pntext|generator|themedata|datastore|latentstyles)[^{}]*(?:\{[^{}]*\}[^{}]*)*\}",
    re.S,
)
_RTF_UNICODE = re.compile(r"\\u(-?\d+)\s?\??")
_RTF_HEX = re.compile(r"\\'([0-9a-fA-F]{2})")
_RTF_BREAK = re.compile(r"\\(?:par|line|pard|sect|page)\b")
_RTF_CONTROL = re.compile(r"\\[a-zA-Z]+-?\d* ?")
_RTF_ESCAPED = re.compile(r"\\([{}\\])")


def _from_rtf(data: bytes) -> str:
    """An RTF's text, with the control words removed.

    RTF is characters on disk, not a binary container, which is why it is read
    here rather than by a parser. The order matters: destinations whose whole
    content is metadata go first, then the escapes are turned back into
    characters, and only then are the remaining control words dropped. Doing it
    the other way round would leave `\\'e9` as a stray e9 in the middle of a
    word.

    Decoded as cp1252 rather than UTF-8: an RTF writes non-ASCII as escapes,
    and the bytes themselves are the ANSI code page.
    """
    text = data.decode("cp1252", errors="replace")
    if not text.lstrip().startswith("{\\rtf"):
        raise UnreadableDocument("content is not RTF (no {\\rtf header)")

    text = _RTF_DESTINATIONS.sub("", text)
    text = _RTF_TABLES.sub("", text)
    text = _RTF_UNICODE.sub(lambda m: _unicode_escape(m.group(1)), text)
    text = _RTF_HEX.sub(
        lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", errors="replace"), text
    )
    text = _RTF_BREAK.sub("\n", text)
    text = _RTF_CONTROL.sub("", text)
    text = _RTF_ESCAPED.sub(r"\1", text)
    text = text.replace("{", "").replace("}", "")

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise UnreadableDocument("no readable text in the RTF")
    return text


def _unicode_escape(raw: str) -> str:
    number = int(raw)
    if number < 0:  # RTF writes code points above 32767 as negative
        number += 65536
    try:
        return chr(number)
    except ValueError:
        return ""
