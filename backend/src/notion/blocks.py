"""Turn a Notion block tree into markdown, and collect the files it carries.

Notion stores a page as a tree of typed blocks and this walks it once, doing
two jobs in one pass: rendering the markdown the pipeline will chunk, and
collecting the `file` and `pdf` blocks whose bytes the poll downloads while
their signed URLs are still fresh.

The walker takes a fetch function rather than a client so the whole module is
testable with plain dicts. Recursion follows `has_children`, except into
`child_page` and `child_database` blocks: those are separate pages that
arrive through search on their own, so descending into them here would index
the same content twice under the wrong identity.

The output has the corpus page shape clickup/word.py and clickup/pdf.py
produce: the page title is the caller's only `#`, so headings here start at
`##`; `* ` and `1. ` lists, pipe tables where they stand, fenced code.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, NamedTuple
from urllib.parse import unquote, urlsplit

from notion.model import FileBlock, plain_text

log = logging.getLogger(__name__)

# A pathological tree must not walk forever. Rejecting an incomplete read is
# what stops pruning mistaking an unseen descendant for a removed file.
MAX_DEPTH = 8

# The uploaded formats the poll downloads. `image` is deliberately absent:
# there is no text in one worth chunking, and OCR is nobody's MVP.
FILE_BLOCK_TYPES = frozenset({"file", "pdf"})

HEADING_PREFIXES = {
    "heading_1": "## ",
    "heading_2": "### ",
    "heading_3": "#### ",
}

FetchChildren = Callable[[str], list[dict]]


class RenderedPage(NamedTuple):
    """What one walk of the tree produced."""

    markdown: str
    file_blocks: list[FileBlock]


def _payload(block: dict[str, Any]) -> dict[str, Any]:
    payload = block.get(block.get("type", ""), {})
    return payload if isinstance(payload, dict) else {}


def _block_text(block: dict[str, Any]) -> str:
    """The rich text of a block's own payload, whatever its type."""
    return plain_text(_payload(block).get("rich_text"))


def _file_details(block: dict[str, Any]) -> tuple[str, str, bool]:
    """(name, url, hosted) for a file-shaped block.

    `hosted` is whether Notion hosts the bytes (type `file`, a signed
    expiring URL the poll must use now) as opposed to an external link
    somebody attached (type `external`, a plain URL that belongs in the
    markdown and, from there, in the reference table).
    """
    payload = _payload(block)
    name = payload.get("name")
    name = name.strip() if isinstance(name, str) else ""

    hosted_file = payload.get("file")
    if isinstance(hosted_file, dict):
        url = hosted_file.get("url")
        if isinstance(url, str) and url.strip():
            if not name:
                name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            return name, url.strip(), True
        return name, "", True

    external = payload.get("external")
    if isinstance(external, dict):
        url = external.get("url")
        if isinstance(url, str) and url.strip():
            return name, url.strip(), False

    return name, "", False


def _url_of(block: dict[str, Any]) -> str:
    """The URL a bookmark, embed or link_preview block carries."""
    url = _payload(block).get("url")
    return url.strip() if isinstance(url, str) else ""


def _render_table(block: dict[str, Any], fetch_children: FetchChildren) -> list[str]:
    """A table block as pipe-delimited markdown rows, header row first."""
    lines: list[str] = []
    for row in fetch_children(str(block.get("id", ""))):
        if not isinstance(row, dict) or row.get("type") != "table_row":
            continue
        cells = (row.get("table_row") or {}).get("cells")
        if not isinstance(cells, list):
            continue
        rendered = [plain_text(cell).replace("|", "\\|").strip() for cell in cells]
        lines.append("| " + " | ".join(rendered) + " |")
        if len(lines) == 1 and rendered:
            # A markdown table needs a separator to be a table at all. Without
            # a header row the first row plays the part, which reads fine and
            # is what the chunker's table handling expects.
            lines.append("|" + " --- |" * len(rendered))
    if lines:
        lines.append("")
    return lines


def render_page(fetch_children: FetchChildren, page_id: str) -> RenderedPage:
    """Walk the page's block tree once. Raises what `fetch_children` raises.

    Letting fetch errors escape is deliberate: the caller decides whether a
    page that cannot be fully read freezes the cursor, and a partially
    rendered page must never be hashed and stored as if it were whole.
    """
    lines: list[str] = []
    file_blocks: list[FileBlock] = []

    def walk(block_id: str, depth: int, indent: str) -> None:
        nonlocal lines
        if depth > MAX_DEPTH:
            raise RuntimeError(
                f"block tree deeper than {MAX_DEPTH} at {block_id}; incomplete read"
            )

        numbered = 0
        for block in fetch_children(block_id):
            if not isinstance(block, dict):
                continue
            if block.get("archived") or block.get("in_trash"):
                continue

            block_type = block.get("type", "")
            text = _block_text(block)
            numbered = numbered + 1 if block_type == "numbered_list_item" else 0
            descend = bool(block.get("has_children"))
            child_indent = indent

            if block_type in HEADING_PREFIXES:
                lines += ["", HEADING_PREFIXES[block_type] + text, ""]
            elif block_type == "paragraph":
                if text:
                    lines += [indent + text, ""]
            elif block_type == "bulleted_list_item" or block_type == "toggle":
                lines.append(f"{indent}* {text}")
                child_indent = indent + "   "
            elif block_type == "numbered_list_item":
                lines.append(f"{indent}{numbered}. {text}")
                child_indent = indent + "   "
            elif block_type == "to_do":
                mark = "x" if _payload(block).get("checked") else " "
                lines.append(f"{indent}* [{mark}] {text}")
                child_indent = indent + "   "
            elif block_type in {"quote", "callout"}:
                lines += [f"{indent}> {line}" for line in (text.splitlines() or [""])]
                lines.append("")
            elif block_type == "code":
                language = _payload(block).get("language", "")
                lines += [f"```{language if isinstance(language, str) else ''}", text, "```", ""]
                descend = False
            elif block_type == "equation":
                expression = _payload(block).get("expression", "")
                if expression:
                    lines += [indent + str(expression), ""]
            elif block_type == "divider":
                lines += ["---", ""]
            elif block_type == "table":
                lines += _render_table(block, fetch_children)
                descend = False
            elif block_type in {"bookmark", "embed", "link_preview"}:
                url = _url_of(block)
                if url and text:
                    lines.append(f"{indent}[{text}]({url})")
                elif url:
                    lines.append(indent + url)
                lines.append("")
            elif block_type in FILE_BLOCK_TYPES:
                name, url, hosted = _file_details(block)
                label = name or "attachment"
                if hosted:
                    file_blocks.append(
                        FileBlock(block_id=str(block.get("id", "")), name=label, url=url)
                    )
                    lines.append(f"{indent}File: {label}")
                elif url:
                    # An externally hosted file is a link, not an upload: the
                    # URL goes into the text, and the reference sweep reads it
                    # from there.
                    lines.append(f"{indent}File: {label} ({url})")
                lines.append("")
                descend = False
            elif block_type == "child_page":
                title = _payload(block).get("title", "")
                if title:
                    lines += [f"{indent}Sub-page: {title}", ""]
                descend = False
            elif block_type == "child_database":
                title = _payload(block).get("title", "")
                if title:
                    lines += [f"{indent}Sub-database: {title}", ""]
                descend = False
            elif block_type in {"column_list", "column", "synced_block"}:
                # Layout containers: nothing of their own, the content is in
                # their children.
                pass
            elif block_type == "image":
                # No text worth chunking; the caption alone would be a chunk
                # that says nothing.
                descend = False
            else:
                if text:
                    lines += [indent + text, ""]
                else:
                    log.debug("skipping unrenderable block type %r", block_type)

            if descend:
                walk(str(block.get("id", "")), depth + 1, child_indent)

    walk(page_id, 1, "")

    markdown = "\n".join(lines)
    while "\n\n\n" in markdown:
        markdown = markdown.replace("\n\n\n", "\n\n")

    return RenderedPage(markdown=markdown.strip(), file_blocks=file_blocks)
