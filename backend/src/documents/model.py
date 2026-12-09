from dataclasses import dataclass, field
from typing import Any


@dataclass
class DocumentSegment:
    """One addressable piece of a document: a page, paragraph, row or cell.

    Segments exist so a finding can point at where it came from. The parsers
    already walked pages, paragraphs and rows to build `content`; this keeps
    the boundaries they were throwing away.

    `index` is the position within the document and `locator` is how a person
    would refer to it ("p. 3", "Sheet1!B14"). The pair is what turns a claim
    back into a place in a file.

    `value` carries a second reading of the same cell where one exists. Only
    XLSX uses it today: `text` holds the formula and `value` the number Excel
    last cached. Nothing here evaluates a formula, so `value` is None when the
    workbook has never been calculated.
    """

    index: int
    kind: str
    locator: str
    text: str
    value: str | None = None


@dataclass
class ParsedDocument:
    """A file the system has read.

    `content` is the whole document as text and remains the field the answer
    path uses. `segments` is additive: it defaults to empty so a document built
    by the existing upload flow, or restored from a client payload that predates
    segments, stays valid.
    """

    name: str
    file_type: str
    content: str
    metadata: dict[str, Any]
    segments: list[DocumentSegment] = field(default_factory=list)
