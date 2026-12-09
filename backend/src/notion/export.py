"""Read a folder of exported Notion pages as though it were the workspace.

The handout the team was given is not the Notion API: it is one `.md` file
per page, a YAML front matter block and then the "Notion-flavored markdown"
Notion's own `view` tool returns, with `<page>`, `<ancestor-path>`,
`<properties>`, `<content>`, `<table>` and `<callout>` tags around ordinary
markdown. This module turns one such file into the same `Page` plus body
markdown the live client produces, and `ExportClient` offers the client
surface `sync.py` reads, so the whole real path (hash, lock, chunk, embed,
write, inventory, prune) runs on the folder unchanged.

    python -m src.notion --from-export C:/path/to/int26-vault-handout

Identity is the page id, so a page ingested from the export and the same
page read live later are one document, replaced rather than duplicated.
"""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from notion.blocks import RenderedPage
from notion.model import Page, iso_to_ms, page_id_from_url
from notion.config import normalise_id

log = logging.getLogger(__name__)


class ExportGone(RuntimeError):
    """The export holds no such page. The export's equivalent of a 404."""


@dataclass(frozen=True)
class ExportedPage:
    page: Page
    markdown: str
    # Why the body is empty, when it is: a blank page, or a database view.
    reason: str = ""


# ------------------------------------------------------------- front matter

_FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)


def _front_matter(text: str) -> tuple[dict[str, Any], str]:
    """The header's keys and the body after it. No YAML library: the export
    writes one scalar per line, and a value in quotes or a JSON list."""
    match = _FRONT_MATTER_RE.match(text)
    if match is None:
        return {}, text
    fields: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not key:
            continue
        if value.startswith("[") or value.startswith("{"):
            try:
                fields[key] = json.loads(value)
                continue
            except ValueError:
                pass
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key] = value
    return fields, text[match.end():]


# ------------------------------------------------------------------- shapes

_PAGE_TAG_RE = re.compile(r"<page\b([^>]*)>", re.IGNORECASE)
_DATABASE_ROOT_RE = re.compile(r"\A\s*<database\b", re.IGNORECASE)
_BLANK_RE = re.compile(r"<blank-page\b", re.IGNORECASE)
_ANCESTORS_RE = re.compile(r"<ancestor-path>(.*?)</ancestor-path>", re.DOTALL | re.IGNORECASE)
_PROPERTIES_RE = re.compile(r"<properties>\s*(\{.*?\})\s*</properties>", re.DOTALL | re.IGNORECASE)
_CONTENT_RE = re.compile(r"<content>(.*?)</content>", re.DOTALL | re.IGNORECASE)
_ATTR_RE = re.compile(r'([a-zA-Z_-]+)="([^"]*)"')
_PREAMBLE_RE = re.compile(r'^Here is the result of "view".*$', re.MULTILINE)


def _attrs(tag: str) -> dict[str, str]:
    return {key: html.unescape(value) for key, value in _ATTR_RE.findall(tag)}


def _parent(ancestors: str) -> tuple[str, str, str]:
    """(parent_type, parent_id, parent_title) from the ancestor path.

    The immediate parent is the first entry: a `<parent-page>` for a page
    under a page, or a `<parent-data-source>` (the collection) followed by
    the database it belongs to for a database row.
    """
    page = re.search(r"<parent-page\b([^>]*)/?>", ancestors, re.IGNORECASE)
    if page:
        attrs = _attrs(page.group(1))
        return "page_id", page_id_from_url(attrs.get("url", "")) or "", attrs.get("title", "")

    source = re.search(r"<parent-data-source\b([^>]*)/?>", ancestors, re.IGNORECASE)
    database = re.search(r"<ancestor-2-database\b([^>]*)/?>", ancestors, re.IGNORECASE)
    if source or database:
        source_attrs = _attrs(source.group(1)) if source else {}
        database_attrs = _attrs(database.group(1)) if database else {}
        identifier = page_id_from_url(database_attrs.get("url", "")) or normalise_id(
            source_attrs.get("url", "").replace("collection://", "")
        )
        title = database_attrs.get("title") or source_attrs.get("name", "")
        return "database_id", identifier, title
    return "", "", ""


def _status(properties: dict[str, Any]) -> tuple[bool, str]:
    """Whether the page has a status property, and what it says."""
    for key, value in properties.items():
        if key.strip().lower() == "status":
            return True, value.strip() if isinstance(value, str) else ""
    return False, ""


# --------------------------------------------------------------------- body

_TABLE_RE = re.compile(r"<table>(.*?)</table>", re.DOTALL | re.IGNORECASE)
_ROW_RE = re.compile(r"<tr>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.DOTALL | re.IGNORECASE)
_CALLOUT_RE = re.compile(r"<callout\b[^>]*>(.*?)</callout>", re.DOTALL | re.IGNORECASE)
_LINK_TAG_RE = re.compile(
    r"<(page|database|mention-page)\b([^>]*)>(.*?)</\1>", re.DOTALL | re.IGNORECASE
)
_MENTION_RE = re.compile(r"<(mention-user|mention-date|mention)\b[^>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*\b[^>]*/?>")
_HEADING_RE = re.compile(r"^(#{1,5}) ", re.MULTILINE)
_BRACES_RE = re.compile(r"^\{\{|\}\}$")
# Inline attributes Notion leaves on a line, `{color="gray"}`: styling, not text.
_INLINE_ATTR_RE = re.compile(r"\s*\{[a-zA-Z_-]+=\"[^\"]*\"\}")


def _cell(text: str) -> str:
    text = _BR_RE.sub(" ", text)
    text = _TAG_RE.sub("", text)
    return " ".join(html.unescape(text).split()).replace("|", "\\|")


def _table(match: re.Match) -> str:
    rows = []
    for row in _ROW_RE.findall(match.group(1)):
        cells = [_cell(cell) for cell in _CELL_RE.findall(row)]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    lines = []
    for index, row in enumerate(rows):
        row = row + [""] * (width - len(row))
        lines.append("| " + " | ".join(row) + " |")
        if index == 0:
            lines.append("|" + " --- |" * width)
    return "\n\n" + "\n".join(lines) + "\n\n"


def _callout(match: re.Match) -> str:
    lines = [line.strip("\t ") for line in match.group(1).strip("\n").splitlines()]
    return "\n" + "\n".join(f"> {line}" for line in lines if line) + "\n\n"


def _link(match: re.Match) -> str:
    attrs = _attrs(match.group(2))
    url = _BRACES_RE.sub("", attrs.get("url", "").strip())
    label = " ".join(html.unescape(_TAG_RE.sub("", match.group(3))).split())
    if url.startswith("collection://") or url.startswith("view://"):
        url = ""
    if url and label:
        return f"[{label}]({url})"
    return label or url


def body_markdown(content: str) -> str:
    """Notion-flavored markdown as the markdown the pipeline chunks.

    Tables become pipe tables, callouts become quotes, page and database
    links become markdown links, mentions become their text, layout tags
    vanish, and any tag left over is stripped with its text kept. The page's
    own headings are pushed down one level so the title stays the only `#`.
    """
    text = content.replace("\r\n", "\n")
    text = _TABLE_RE.sub(_table, text)
    text = _CALLOUT_RE.sub(_callout, text)
    text = _LINK_TAG_RE.sub(_link, text)
    text = _MENTION_RE.sub(lambda m: m.group(2), text)
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    text = _INLINE_ATTR_RE.sub("", text)
    text = _HEADING_RE.sub(lambda m: "#" + m.group(1) + " ", text)
    lines = [line.rstrip() for line in text.splitlines()]
    text = "\n".join(line.lstrip("\t") for line in lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


# --------------------------------------------------------------------- page

def read_export(path: Path) -> ExportedPage | None:
    """One exported page, or None when the file is not one."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        log.warning("could not read %s: %s", path.name, err)
        return None

    fields, rest = _front_matter(text)
    rest = _PREAMBLE_RE.sub("", rest, count=1).strip()

    identifier = normalise_id(str(fields.get("id") or "")) or (
        page_id_from_url(str(fields.get("source_url") or "")) or ""
    )
    if not identifier:
        tag = _PAGE_TAG_RE.search(rest)
        if tag:
            identifier = page_id_from_url(_attrs(tag.group(1)).get("url", "")) or ""
    if not identifier:
        log.warning("no page id in %s, skipping", path.name)
        return None

    ancestors = _ANCESTORS_RE.search(rest)
    parent_type, parent_id, parent_title = _parent(ancestors.group(1) if ancestors else "")

    properties: dict[str, Any] = {}
    found = _PROPERTIES_RE.search(rest)
    if found:
        try:
            parsed = json.loads(found.group(1))
            if isinstance(parsed, dict):
                properties = parsed
        except ValueError:
            pass
    has_status, status_name = _status(properties)

    title = str(fields.get("title") or properties.get("title") or properties.get("Page Title") or "").strip()
    extracted = fields.get("extracted_at") or fields.get("corpus_built_at")

    extra = {
        key: fields[key]
        for key in ("nature", "source_hub", "ancestors", "access_roles", "classification_rationale")
        if fields.get(key) not in (None, "", [])
    }
    page = Page(
        id=identifier,
        title=title or "Untitled",
        last_edited_ms=iso_to_ms(extracted if isinstance(extracted, str) else ""),
        parent_type=parent_type,
        parent_id=parent_id,
        parent_title=parent_title,
        has_status=has_status,
        status_name=status_name,
        sensitivity=str(fields.get("sensitivity") or ""),
        extra=extra,
    )

    if _DATABASE_ROOT_RE.match(rest):
        return ExportedPage(page, "", "a database view, with no prose of its own")
    if _BLANK_RE.search(rest):
        return ExportedPage(page, "", "a blank page")

    content = _CONTENT_RE.search(rest)
    markdown = body_markdown(content.group(1)) if content else ""
    return ExportedPage(page, markdown, "" if markdown else "no content")


class ExportClient:
    """The client surface `sync.py` reads, answered from a folder.

    Read-only, and read once: the folder is scanned when the client is made,
    so a poll sees one consistent listing. Nothing here downloads or embeds.
    Sync uses exports only to seed missing page bodies; they cannot establish
    live resource absence or replace existing documents.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        self._pages: dict[str, ExportedPage] = {}
        self.unreadable = 0
        for path in sorted(self.root.rglob("*.md")):
            if path.name.lower() == "readme.md":
                continue
            exported = read_export(path)
            if exported is None:
                self.unreadable += 1
                continue
            self._pages[exported.page.id] = exported
        log.info("export at %s: %d page(s), %d unreadable file(s)", self.root, len(self._pages), self.unreadable)

    def close(self) -> None:
        return None

    def pages_edited_since(self, cursor_ms: int) -> list[Page]:
        return sorted(
            (item.page for item in self._pages.values() if item.page.last_edited_ms > cursor_ms),
            key=lambda page: (page.last_edited_ms, page.id),
        )

    def _exported(self, page_id: str) -> ExportedPage:
        exported = self._pages.get(normalise_id(page_id))
        if exported is None:
            raise ExportGone(f"{page_id} is not in the export")
        return exported

    def get_page(self, page_id: str) -> Page:
        return self._exported(page_id).page

    def parent_title(self, parent_type: str, parent_id: str) -> str:
        exported = self._pages.get(parent_id)
        return exported.page.title if exported else ""

    def render_page(self, page_id: str) -> RenderedPage:
        exported = self._exported(page_id)
        if exported.reason:
            log.info("nothing to index on %s: %s", exported.page.url, exported.reason)
        return RenderedPage(markdown=exported.markdown, file_blocks=[])

    def get_block(self, block_id: str) -> dict[str, Any]:
        raise ExportGone(f"an export holds no blocks: {block_id}")

    def download_file(self, url: str, *, max_bytes: int | None = None) -> bytes:
        raise ExportGone("an export holds no files to download")

    def comments_for(self, page_id: str) -> list:
        return []

    def user_name(self, user_id: str) -> str:
        return ""
