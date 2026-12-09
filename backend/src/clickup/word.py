"""A Word file as Markdown in the shape of the corpus pages.

The shared parser (`documents.parser`, main's copy, unchanged here) flattens a
.docx: every paragraph becomes a line, a heading loses its level, every table
is written after the last paragraph, code loses its indentation. A page in that
shape chunks badly. The header-aware chunker cannot see sections that are not
marked, and a table that has drifted 200 lines from the heading that explains
it is retrieved with no context, or its heading is retrieved with no data.

This reader walks the document body in order and writes what the corpus pages
are made of: `##` headings, `* ` and `1. ` lists with their nesting, pipe
tables where they stand, fenced code with its indentation, bold and links.
Levels start at `##` because the page's `#` is the task name, written by the
context header in `clickup.documents`.

What it decides, and how:

- A heading is a paragraph in the Title style (`##`) or a Heading N style
  (`#` times N+1, capped at six). A short paragraph whose every run is bold,
  with no trailing period, is a heading too: that is what a heading looks like
  in a document written without styles, and the cost of being wrong, a bold
  warning line becoming a section boundary, is small.
- Code is a paragraph in a code-like style or set entirely in a monospace
  font. Consecutive code paragraphs are one fenced block, indentation kept,
  tabs widened.
- A list item is a paragraph carrying Word numbering, its own or its style's.
  Bullet or number comes from the numbering definition, the level from `ilvl`.
  Numbering continues across intervening paragraphs, as Word's does.
- A table with two or more columns is a pipe table with its first row as the
  header. A one-column table is written as paragraphs: that is how Word users
  draw a callout box, and a one-column pipe table says nothing a paragraph
  does not.
- Tracked changes read as accepted: an insertion or a move is kept where it
  lands, a deletion and the place a move left are dropped. Text inside an
  inline content control, a smart tag or a simple field is read like any other.
  python-docx sees none of it, since it reads only a paragraph's direct runs.
- Images, footnotes, headers, footers, text boxes and comments are dropped.

Failure policy: anything that raises is left to the caller. `readers.to_markdown`
falls back to the flat parser and logs the reason, so a document that indexed
yesterday still indexes today, only flatter.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.hyperlink import Hyperlink
from docx.text.paragraph import Paragraph
from docx.text.run import Run

# Fonts that mean "this is code". Matched on the lowercase family name; any
# name containing "mono" or starting with "courier" counts too.
MONOSPACE_FONTS: frozenset[str] = frozenset(
    {
        "consolas",
        "menlo",
        "monaco",
        "lucida console",
        "source code pro",
        "fira code",
        "jetbrains mono",
        "cascadia code",
        "inconsolata",
        "andale mono",
    }
)

_CODE_STYLE = re.compile(r"code|preformatted|macro|verbatim|source", re.IGNORECASE)
_HEADING_STYLE = re.compile(r"^heading\s*(\d)", re.IGNORECASE)
_LIST_STYLE = re.compile(r"^list\s*(bullet|number)\s*(\d)?", re.IGNORECASE)
_BULLET_START = re.compile(r"^\s*[•·▪◦‣■●○\-–—*]\s")

# The bold-paragraph heading heuristic: short, one line, not a sentence.
_HEADING_MAX_CHARS = 80
_HEADING_MAX_WORDS = 12

# Three spaces per list level, the corpus convention: 10,318 of its 12,310
# nested bullets sit at three, and three is enough under both `* ` and `1. `.
INDENT = "   "


@dataclass
class _Numbering:
    """numId -> {ilvl -> numFmt}, read once from the numbering part."""

    formats: dict[str, dict[int, str]] = field(default_factory=dict)

    @classmethod
    def read(cls, document) -> _Numbering:
        formats: dict[str, dict[int, str]] = {}
        try:
            numbering = document.part.numbering_part.element
        except Exception:  # noqa: BLE001 - a document with no numbering part
            return cls(formats)

        abstract: dict[str, dict[int, str]] = {}
        for definition in numbering.findall(qn("w:abstractNum")):
            levels: dict[int, str] = {}
            for level in definition.findall(qn("w:lvl")):
                fmt = level.find(qn("w:numFmt"))
                try:
                    index = int(level.get(qn("w:ilvl")) or 0)
                except ValueError:
                    continue
                levels[index] = (fmt.get(qn("w:val")) if fmt is not None else None) or "decimal"
            abstract[definition.get(qn("w:abstractNumId")) or ""] = levels

        for num in numbering.findall(qn("w:num")):
            link = num.find(qn("w:abstractNumId"))
            if link is None:
                continue
            formats[num.get(qn("w:numId")) or ""] = dict(abstract.get(link.get(qn("w:val")) or "", {}))
        return cls(formats)

    def is_bullet(self, num_id: str, level: int) -> bool:
        levels = self.formats.get(num_id, {})
        fmt = levels.get(level) or levels.get(0) or "decimal"
        return fmt == "bullet"


@dataclass
class _ListItem:
    num_id: str
    level: int
    bullet: bool


def word_to_markdown(data: bytes) -> str:
    """The document body as Markdown. Raises on anything python-docx refuses."""
    document = Document(io.BytesIO(data))
    numbering = _Numbering.read(document)
    styled_headings = any(_style_heading_level(p) for p in document.paragraphs)
    writer = _Writer(numbering=numbering, bold_heading_level=3 if styled_headings else 2)

    for block in _blocks(document.element.body, document):
        if isinstance(block, Table):
            writer.table(block)
        else:
            writer.paragraph(block)

    return writer.render()


# ------------------------------------------------------------------ walking


def _blocks(container, document):
    """Paragraphs and tables in document order, descending into content controls."""
    for element in container.iterchildren():
        if element.tag == qn("w:p"):
            yield Paragraph(element, document)
        elif element.tag == qn("w:tbl"):
            yield Table(element, document)
        elif element.tag == qn("w:sdt"):
            if _is_placeholder(element):
                continue
            content = element.find(qn("w:sdtContent"))
            if content is not None:
                yield from _blocks(content, document)


def _is_placeholder(sdt) -> bool:
    """A content control still showing its prompt ("Click or tap here to enter text.")."""
    properties = sdt.find(qn("w:sdtPr"))
    return properties is not None and properties.find(qn("w:showingPlcHdr")) is not None


# Every run a reader of the document sees, wherever it sits in the paragraph.
# Deleted and moved-away text is not seen; a text box's own paragraphs are
# dropped by policy; a Fallback repeats its Choice, so reading both would say
# everything twice. An empty content control shows its prompt, which is Word's
# text and not the author's.
_VISIBLE_RUNS = (
    ".//w:r[not(ancestor::w:del) and not(ancestor::w:moveFrom)"
    " and not(ancestor::w:txbxContent) and not(ancestor::*[local-name()='Fallback'])"
    " and not(ancestor::w:sdt[w:sdtPr/w:showingPlcHdr])]"
)


def _visible_runs(paragraph: Paragraph):
    """(run, whether it sits in a link, the link's address), in document order."""
    for element in paragraph._p.xpath(_VISIBLE_RUNS):
        link = element.xpath("ancestor::w:hyperlink[1]")
        if link:
            yield Run(element, paragraph), True, Hyperlink(link[0], paragraph).address or ""
        else:
            yield Run(element, paragraph), False, ""


def _paragraph_text(paragraph: Paragraph) -> str:
    return "".join(run.text for run, _, _ in _visible_runs(paragraph))


def _text_runs(paragraph: Paragraph) -> list[Run]:
    """The runs outside links that carry text: what the code and heading tests judge."""
    return [
        run for run, in_link, _ in _visible_runs(paragraph) if not in_link and run.text.strip()
    ]


def _style_chain(style):
    seen = set()
    while style is not None and id(style) not in seen:
        seen.add(id(style))
        yield style
        style = getattr(style, "base_style", None)


def _style_name(paragraph: Paragraph) -> str:
    style = paragraph.style
    return (style.name or "") if style is not None else ""


def _style_heading_level(paragraph: Paragraph) -> int:
    """0 when the style is not a heading; otherwise the Markdown level."""
    name = _style_name(paragraph)
    if name.lower() == "title":
        return 2
    match = _HEADING_STYLE.match(name)
    if match:
        return min(int(match.group(1)) + 1, 6)
    return 0


def _font_name(run, paragraph: Paragraph) -> str:
    name = run.font.name
    if not name and run.style is not None:
        name = run.style.font.name
    if not name:
        for style in _style_chain(paragraph.style):
            if style.font.name:
                name = style.font.name
                break
    return (name or "").lower()


def _is_monospace(name: str) -> bool:
    return bool(name) and (name in MONOSPACE_FONTS or "mono" in name or name.startswith("courier"))


def _is_code(paragraph: Paragraph) -> bool:
    if _CODE_STYLE.search(_style_name(paragraph)):
        return True
    runs = _text_runs(paragraph)
    if not runs:
        return False
    return all(_is_monospace(_font_name(run, paragraph)) for run in runs)


def _effective_bold(run, paragraph: Paragraph) -> bool:
    if run.bold is not None:
        return bool(run.bold)
    if run.style is not None and run.style.font.bold is not None:
        return bool(run.style.font.bold)
    for style in _style_chain(paragraph.style):
        if style.font.bold is not None:
            return bool(style.font.bold)
    return False


def _effective_italic(run, paragraph: Paragraph) -> bool:
    if run.italic is not None:
        return bool(run.italic)
    if run.style is not None and run.style.font.italic is not None:
        return bool(run.style.font.italic)
    return False


def _looks_like_heading(paragraph: Paragraph, text: str) -> bool:
    """Every run bold, short, and not a sentence."""
    stripped = text.strip()
    if not (3 <= len(stripped) <= _HEADING_MAX_CHARS):
        return False
    if len(stripped.split()) > _HEADING_MAX_WORDS:
        return False
    if stripped[-1] in ".,;" or _BULLET_START.match(stripped):
        return False
    runs = _text_runs(paragraph)
    if not runs:
        return False
    return all(_effective_bold(run, paragraph) for run in runs)


def _list_item(paragraph: Paragraph, numbering: _Numbering) -> _ListItem | None:
    """The paragraph's own numbering first; then its style's name; then its style's numbering.

    A built-in "List Bullet 2" carries its own numbering at level 0 and nests
    by indentation alone, so the number in the style name is the level and
    wins over the numbering it happens to reference. Numbering the paragraph
    sets itself is deliberate and wins over both.
    """
    num_pr = paragraph._p.pPr.numPr if paragraph._p.pPr is not None else None
    if num_pr is not None:
        item = _from_numbering(num_pr, numbering)
        if item is not None:
            return item

    match = _LIST_STYLE.match(_style_name(paragraph))
    if match:
        return _ListItem(
            num_id=f"style:{match.group(1).lower()}",
            level=max(int(match.group(2) or 1) - 1, 0),
            bullet=match.group(1).lower() == "bullet",
        )

    for style in _style_chain(paragraph.style):
        p_pr = style.element.pPr
        if p_pr is not None and p_pr.numPr is not None:
            return _from_numbering(p_pr.numPr, numbering)
    return None


def _from_numbering(num_pr, numbering: _Numbering) -> _ListItem | None:
    num_id = str(num_pr.numId.val) if num_pr.numId is not None else ""
    level = int(num_pr.ilvl.val) if num_pr.ilvl is not None else 0
    if not num_id or num_id == "0":
        return None
    return _ListItem(num_id=num_id, level=level, bullet=numbering.is_bullet(num_id, level))


# ----------------------------------------------------------------- rendering


def _wrap(text: str, before: str, after: str) -> str:
    """Markers hugging the text, whitespace outside them."""
    match = re.match(r"^(\s*)(.*?)(\s*)$", text, re.DOTALL)
    lead, core, trail = match.groups() if match else ("", text, "")
    if not core:
        return text
    return f"{lead}{before}{core}{after}{trail}"


def _literal(text: str) -> str:
    """A paragraph that begins with `#` is prose, not a heading, and says so."""
    return "\\" + text if text.startswith("#") else text


def _inline(paragraph: Paragraph, *, plain: bool = False, one_line: bool = False) -> str:
    """The paragraph's text with bold, italic and links as Markdown.

    `plain` drops bold and italic, for headings and list markers that carry
    their own emphasis. `one_line` turns manual line breaks into spaces; a
    paragraph keeps them, since a break inside a paragraph is usually a list
    somebody typed without list formatting.
    """
    pieces: list[tuple[str, bool, bool, str]] = []
    for run, in_link, href in _visible_runs(paragraph):
        text = run.text
        if not text:
            continue
        if in_link:
            pieces.append((text, False, False, href))
        else:
            pieces.append(
                (text, _effective_bold(run, paragraph), _effective_italic(run, paragraph), "")
            )

    merged: list[list] = []
    for text, bold, italic, href in pieces:
        if merged and merged[-1][1:] == [bold, italic, href]:
            merged[-1][0] += text
        else:
            merged.append([text, bold, italic, href])

    out: list[str] = []
    for text, bold, italic, href in merged:
        text = text.replace("\t", " ")
        if one_line:
            text = text.replace("\n", " ")
        if href:
            out.append(_wrap(text, "[", f"]({href})"))
            continue
        if bold and not plain and text.strip():
            text = _wrap(text, "**", "**")
        if italic and not plain and text.strip():
            text = _wrap(text, "*", "*")
        out.append(text)
    joined = re.sub(r"[ ]{2,}", " ", "".join(out))
    return "\n".join(line.strip() for line in joined.split("\n")).strip()


def _cell_text(cell: _Cell, numbering: _Numbering) -> str:
    parts: list[str] = []
    for paragraph in cell.paragraphs:
        text = _inline(paragraph, one_line=True)
        if not text:
            continue
        if _list_item(paragraph, numbering) is not None:
            text = f"* {text}"
        parts.append(text)
    return " ".join(parts).replace("|", "\\|")


class _Writer:
    def __init__(self, *, numbering: _Numbering, bold_heading_level: int) -> None:
        self._numbering = numbering
        self._bold_heading_level = bold_heading_level
        self._blocks: list[str] = []
        self._code: list[str] = []
        self._list: list[str] = []
        self._counters: dict[tuple[str, int], int] = {}

    # ---- blocks

    def _close_code(self) -> None:
        if not self._code:
            return
        body = "\n".join(self._code).rstrip()
        fence = "```"
        while fence in body:
            fence += "`"
        self._blocks.append(f"{fence}\n{body}\n{fence}")
        self._code = []

    def _close_list(self) -> None:
        if self._list:
            self._blocks.append("\n".join(self._list))
            self._list = []

    def _close_all(self) -> None:
        self._close_code()
        self._close_list()

    def paragraph(self, paragraph: Paragraph) -> None:
        raw = _paragraph_text(paragraph)
        if not raw.strip():
            self._close_all()
            return

        level = _style_heading_level(paragraph)
        if level:
            self._close_all()
            self._blocks.append(f"{'#' * level} {_inline(paragraph, plain=True, one_line=True)}")
            return

        if _is_code(paragraph):
            self._close_list()
            self._code.append(raw.replace("\t", "    ").rstrip())
            return

        item = _list_item(paragraph, self._numbering)
        if item is not None:
            self._close_code()
            self._list.append(
                f"{INDENT * item.level}{self._marker(item)}{_inline(paragraph, one_line=True)}"
            )
            return

        self._close_all()
        if _looks_like_heading(paragraph, raw):
            # The first bold line of a document is its title, whatever else the
            # document does with bold lines further down.
            level = 2 if not self._blocks else self._bold_heading_level
            self._blocks.append(f"{'#' * level} {_inline(paragraph, plain=True, one_line=True)}")
            return

        self._blocks.append(_literal(_inline(paragraph)))

    def _marker(self, item: _ListItem) -> str:
        if item.bullet:
            return "* "
        key = (item.num_id, item.level)
        self._counters[key] = self._counters.get(key, 0) + 1
        for other in [k for k in self._counters if k[0] == item.num_id and k[1] > item.level]:
            del self._counters[other]
        return f"{self._counters[key]}. "

    def table(self, table: Table) -> None:
        self._close_all()
        rows: list[list[str]] = []
        for tr in table._tbl.tr_lst:
            cells = [_cell_text(_Cell(tc, table), self._numbering) for tc in tr.tc_lst]
            if any(cell.strip() for cell in cells):
                rows.append(cells)
        if not rows:
            return

        width = max(len(row) for row in rows)
        if width == 1:
            # A callout box: its paragraphs, lists and headings render as they
            # would outside the box.
            for tr in table._tbl.tr_lst:
                for tc in tr.tc_lst:
                    for paragraph in _Cell(tc, table).paragraphs:
                        self.paragraph(paragraph)
            self._close_all()
            return

        rows = [row + [""] * (width - len(row)) for row in rows]
        lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
        lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
        self._blocks.append("\n".join(lines))

    def render(self) -> str:
        self._close_all()
        return "\n\n".join(block for block in self._blocks if block.strip()).strip()
