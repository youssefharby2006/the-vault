"""A PDF as Markdown in the shape of the corpus pages, as far as a PDF allows.

A PDF carries no structure, only glyphs at positions. pypdf's plain extraction
returns each page's lines in reading order, wrapped where the layout wrapped
them, with running headers and footers interleaved and no way to tell a
heading from a sentence. This reader recovers what position, font size and
font weight make recoverable:

- Lines are rebuilt from the text runs pypdf visits, split where it inserts a
  newline or where the vertical position moves.
- The body size is the font size that carries the most characters. A short line
  set at least a fifth larger than the body is a heading: the largest such size
  is `##`, every other one `###`. In a document that never changes size, a
  short bold line is a heading instead, `##` when larger than the body and
  `###` at it; where size does the work, bold is emphasis, and a printed email
  full of bold names must not become a list of sections. Consecutive heading
  lines of one level with normal spacing are one heading that wrapped.
  Levels start at `##` because the page's `#` is the task name, written by the
  context header in `clickup.documents`.
- Lines with no larger gap between them than the page's usual line spacing are
  one paragraph, joined with spaces. A short line that ends a sentence ends the
  paragraph. A line ending in a hyphen is joined to the next without a space
  and keeps its hyphen: "auto-cleanup" split at the hyphen is far more common
  in generated PDFs than a word hyphenated by a typesetter.
- A line in the top or bottom tenth of the page whose text, digits ignored,
  repeats on most pages is a running header or footer and is dropped, as is a
  line there that is only a page number. Only there: a date, a year or a figure
  on a line of its own further in is body text. A one-page document has no
  running lines to compare, so there only a labelled "Page 3" or "3 of 10" goes.
- A line starting with a bullet glyph is a list item and keeps its own line,
  with the corpus bullet `* `; a numbered line keeps its number.
- Letter-spaced titles ("S A L E S") are collapsed.

Tables are not recovered: their cells arrive as words on a line, and finding the
columns needs a layout engine this is not. A scanned PDF with no text layer
produces nothing, as before, and `readers.to_markdown` reports it.

Failure policy: anything that raises is left to the caller. `readers.to_markdown`
falls back to the flat parser and logs the reason.
"""

from __future__ import annotations

import io
import math
import re
from collections import Counter
from itertools import pairwise
from dataclasses import dataclass
from statistics import median

from pypdf import PdfReader

HEADING_RATIO = 1.2
HEADING_MAX_CHARS = 120
BOLD_HEADING_MAX_CHARS = 100
BOLD_HEADING_MAX_WORDS = 15
PARAGRAPH_GAP_RATIO = 1.6
HEADING_GAP_RATIO = 1.8
SHORT_LINE_RATIO = 0.6
EDGE_FRACTION = 0.1

_BULLET = re.compile(r"^[•·▪◦‣■●○\-–—*]\s+")
_NUMBERED = re.compile(r"^\d{1,3}[.)]\s+")
_PAGE_NUMBER = re.compile(r"^(page\s+)?[\d\s/]+(of\s+\d+)?$", re.IGNORECASE)
# The forms that say they are a page number, for a document with one page,
# where a bare "2025" at the foot is as likely a year as a page.
_PAGE_LABEL = re.compile(r"^(page\s+\d+(\s+of\s+\d+)?|\d+\s+of\s+\d+)$", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?:]$")
_BOLD_FONT = re.compile(r"bold|black|heavy|semibold|demibold", re.IGNORECASE)


@dataclass
class _Line:
    page: int
    y: float
    size: int
    bold: bool
    text: str


def pdf_to_markdown(data: bytes) -> str:
    """The document's text as Markdown. Raises on anything pypdf refuses."""
    reader = PdfReader(io.BytesIO(data))
    pages = [_lines(page, index) for index, page in enumerate(reader.pages)]
    pages = _drop_running_lines(pages)

    counted: Counter[int] = Counter()
    for lines in pages:
        for line in lines:
            counted[line.size] += len(line.text)
    if not counted:
        return ""
    body_size = counted.most_common(1)[0][0]
    heading_sizes = sorted(
        {size for size in counted if size >= body_size * HEADING_RATIO}, reverse=True
    )

    # One list for the whole document, so a paragraph that continues on the
    # next page is one paragraph. The running lines are already gone.
    lines = [line for page_lines in pages for line in page_lines]
    blocks = _blocks(lines, body_size, heading_sizes)
    return "\n\n".join(block for block in blocks if block.strip()).strip()


# ---------------------------------------------------------------- collecting


def _effective_size(font_size, tm, cm) -> int:
    scale = abs(tm[3]) or abs(tm[0]) or 1.0
    page_scale = abs(cm[3]) or abs(cm[0]) or 1.0
    size = (font_size or 1.0) * scale * page_scale
    if not math.isfinite(size) or size <= 0:
        return 1
    return max(round(size), 1)


def _is_bold(font_dict) -> bool:
    if not font_dict:
        return False
    return bool(_BOLD_FONT.search(str(font_dict.get("/BaseFont", ""))))


def _lines(page, index: int) -> list[_Line]:
    lines: list[_Line] = []
    current: list[str] = []
    sizes: Counter[int] = Counter()
    bold_chars = 0
    current_y: float | None = None

    def flush() -> None:
        nonlocal current, sizes, bold_chars, current_y
        text = _collapse_letter_spacing("".join(current).strip())
        if text and sizes:
            total = sum(sizes.values()) or 1
            lines.append(
                _Line(
                    page=index,
                    y=current_y or 0.0,
                    size=sizes.most_common(1)[0][0],
                    bold=bold_chars >= 0.8 * total,
                    text=text,
                )
            )
        current, sizes, bold_chars, current_y = [], Counter(), 0, None

    def visit(text, cm, tm, font_dict, font_size) -> None:
        nonlocal current_y, bold_chars
        if not text:
            return
        size = _effective_size(font_size, tm, cm)
        y = tm[5] * (cm[3] or 1.0) + cm[5]
        bold = _is_bold(font_dict)
        for position, part in enumerate(text.split("\n")):
            if position:
                flush()
            if not part:
                continue
            if current_y is not None and abs(y - current_y) > size * 0.5:
                flush()
            if current_y is None:
                current_y = y
            current.append(part)
            chars = len(part.strip())
            sizes[size] += chars
            if bold:
                bold_chars += chars

    page.extract_text(visitor_text=visit)
    flush()
    return lines


def _collapse_letter_spacing(text: str) -> str:
    tokens = [token for token in text.split(" ") if token]
    if len(tokens) >= 6 and sum(len(token) == 1 for token in tokens) >= 0.7 * len(tokens):
        return re.sub(r"[ ]{2,}", " ", re.sub(r"(?<=\S) (?=\S)", "", text)).strip()
    return text


# ------------------------------------------------------- headers and footers


def _normalised(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d", "", text)).strip().lower()


def _drop_running_lines(pages: list[list[_Line]]) -> list[list[_Line]]:
    """Lines near the page edges that repeat on most pages are furniture.

    The page-number test is held to the edges as well. A line of digits and
    slashes anywhere else is a date, a year or a figure, and dropping it loses
    the one number a question about the document is likely to ask for.
    """
    ys = [line.y for lines in pages for line in lines]
    if not ys:
        return pages
    top, bottom = max(ys), min(ys)
    margin = (top - bottom) * EDGE_FRACTION

    def at_edge(line: _Line) -> bool:
        return line.y >= top - margin or line.y <= bottom + margin

    number = _PAGE_NUMBER if len(pages) >= 2 else _PAGE_LABEL
    pages = [
        [line for line in lines if not (at_edge(line) and number.match(line.text))]
        for lines in pages
    ]
    if len(pages) < 2:
        return pages

    seen_on: Counter[str] = Counter()
    for lines in pages:
        keys = {_normalised(line.text) for line in lines if at_edge(line)}
        seen_on.update(key for key in keys if key)
    threshold = max(2, math.ceil(len(pages) / 2))
    running = {key for key, count in seen_on.items() if count >= threshold}

    return [
        [line for line in lines if not (at_edge(line) and _normalised(line.text) in running)]
        for lines in pages
    ]


# --------------------------------------------------------------- paragraphs


def _heading_level(line: _Line, body_size: int, heading_sizes: list[int]) -> int:
    text = line.text
    if heading_sizes and line.size in heading_sizes and len(text) <= HEADING_MAX_CHARS:
        return 2 if line.size == heading_sizes[0] else 3
    if (
        not heading_sizes
        and line.bold
        and line.size >= body_size
        and len(text) <= BOLD_HEADING_MAX_CHARS
        and len(text.split()) <= BOLD_HEADING_MAX_WORDS
        and text[-1] not in ".,;"
        and not _BULLET.match(text)
    ):
        return 2 if line.size > body_size else 3
    return 0


def _blocks(lines: list[_Line], body_size: int, heading_sizes: list[int]) -> list[str]:
    if not lines:
        return []

    gaps = [
        previous.y - line.y
        for previous, line in pairwise(lines)
        if previous.y - line.y > 0 and previous.size == body_size and line.size == body_size
    ]
    line_height = median(gaps) if gaps else body_size * 1.3
    longest = max(len(line.text) for line in lines)

    blocks: list[str] = []
    current: list[str] = []
    previous: _Line | None = None
    previous_level = 0

    def flush() -> None:
        nonlocal current
        if current:
            text = " ".join(current)
            # A line that begins with `#` is prose (a column named "#", say),
            # not a heading, and the escape says so to the chunker.
            blocks.append("\\" + text if text.startswith("#") else text)
        current = []

    for line in lines:
        text = line.text
        level = _heading_level(line, body_size, heading_sizes)
        if level:
            gap = previous.y - line.y if previous is not None else math.inf
            wrapped = (
                previous_level == level
                and previous is not None
                and previous.page == line.page
                and 0 < gap <= max(line.size, previous.size) * HEADING_GAP_RATIO
                and blocks
            )
            if wrapped:
                blocks[-1] = f"{blocks[-1]} {text.rstrip(':')}"
            else:
                flush()
                blocks.append(f"{'#' * level} {text.rstrip(':')}")
            previous, previous_level = line, level
            continue

        starts_item = bool(_BULLET.match(text) or _NUMBERED.match(text))
        if starts_item:
            text = _BULLET.sub("* ", text)

        new_block = (
            previous is None
            or starts_item
            or previous_level > 0
            or previous.size != line.size
            or (previous.y - line.y) > line_height * PARAGRAPH_GAP_RATIO
            or (
                _SENTENCE_END.search(previous.text)
                and len(previous.text) < longest * SHORT_LINE_RATIO
            )
        )
        if new_block:
            flush()
            current.append(text)
        elif current and current[-1].endswith("-") and text[:1].islower():
            current[-1] = current[-1] + text
        else:
            current.append(text)
        previous, previous_level = line, 0

    flush()
    return blocks
