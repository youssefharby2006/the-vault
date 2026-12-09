"""The table commands' shape: an optional task or page, then the question or questions.

    /comments <task link or id, or page link> <question>
    /clickup  <task link or id> ["question one", "question two"]
    /notion   <page link or id> <question>

The same grammar as `/attachment`, minus the attachment link: every command
reads the same way, and the parser is the one in attachments.request rather
than a second one that would drift from it. A task or page narrows retrieval
to it; without one the whole table is read. Several questions get one answer
each, on one source list.

A Notion page is named by any of its links (notion.so, notion.site,
app.notion.com) or by its bare 32-hex id. It is pulled out before the shared
parser runs, because that parser reads any non-ClickUp link as an attachment
link and would refuse it. `/clickup` refuses a page and `/notion` refuses a
task, rather than narrowing to nothing; `/comments` takes either.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from attachments.request import parse_request
from notion.model import PAGE_ID_RE, page_id_from_url
from orchestration.commands import COMMAND_NAMES

EXAMPLES = {
    "docs": "/docs where is the client onboarding checklist",
    "comments": (
        '/comments 868j1zcc7 ["what did the client say about the deadline", '
        '"who signed off"]'
    ),
    "clickup": "/clickup 868j1zcc7 what did the report recommend",
    "notion": (
        "/notion https://www.notion.so/Onboarding-3d3e594a4130808d941fdd026c2ffb72 "
        "what is on the checklist"
    ),
}

_LEADING = "('\""
_TRAILING = ".,;:!?'\")"
# `page:<id>` and `task:<id>` both name a page when the id has Notion's shape.
_PAGE_PREFIXES = ("page:", "page=", "task:", "task=")


class LocalRequestError(ValueError):
    """The command cannot be carried out. The message is for the person."""


@dataclass
class LocalRequest:
    queries: list[str] = field(default_factory=list)
    # A ClickUp task id, or a Notion page id (32 hex digits).
    task_id: str | None = None

    @property
    def query(self) -> str:
        """Every question in one string, for the transcript and the log."""
        return " / ".join(self.queries)


def _page_ref(token: str) -> str | None:
    """The Notion page id this token names, or None."""
    bare = token.strip(_LEADING).rstrip(_TRAILING)
    lowered = bare.lower()
    for prefix in _PAGE_PREFIXES:
        if lowered.startswith(prefix):
            bare = bare[len(prefix):]
            break
    if PAGE_ID_RE.match(bare):
        return bare.replace("-", "").lower()
    return page_id_from_url(bare)


def _split_pages(text: str) -> tuple[str, list[str]]:
    """The text with every Notion page reference cut out, and those ids.

    Only outside a bracketed question list: inside it a question is taken
    verbatim, and a link there is the divider's business to refuse.
    """
    opening = text.find("[")
    head, tail = (text, "") if opening < 0 else (text[:opening], text[opening:])
    kept: list[str] = []
    pages: list[str] = []
    for raw in head.split():
        page_id = _page_ref(raw)
        if page_id:
            pages.append(page_id)
        else:
            kept.append(raw)
    return f"{' '.join(kept)} {tail}".strip(), pages


def parse_local_request(text: str, *, source: str) -> LocalRequest:
    """Split the text after the command into its task or page and its questions.

    Refuses rather than guesses: an attachment link belongs to `/attachment`,
    two tasks is one too many, and words left outside a question list are
    either a question that should have been in it or a mistyped reference.
    """
    command = COMMAND_NAMES.get(source) or f"/{source}"
    without_pages, pages = _split_pages(text or "")
    parsed = parse_request(without_pages)

    if parsed.attachment_refs:
        raise LocalRequestError(
            f"{command} reads what is already indexed, so it takes no attachment "
            f"link. To read {parsed.attachment_refs[0]}, use /attachment."
        )

    if len(parsed.task_refs) + len(set(pages)) > 1:
        what = "page" if source == "notion" else "task"
        if source == "docs":
            what = "task or page"
        raise LocalRequestError(f"One {what} at a time: name a single {what} link or id.")

    if parsed.stray:
        raise LocalRequestError(
            f"Could not place {parsed.stray!r}: put every question inside the "
            "list, and only a task or page link or id outside it."
        )

    if not parsed.queries:
        example = EXAMPLES.get(source)
        raise LocalRequestError(
            f"Ask something after {command}"
            + (f", for example: {example}" if example else ".")
        )

    if pages and source == "clickup":
        raise LocalRequestError(
            "/clickup reads ClickUp tasks, and that is a Notion page. Use /notion for it."
        )
    if parsed.task_refs and source == "notion":
        raise LocalRequestError(
            f"/notion reads Notion pages, and {parsed.task_refs[0]} is a ClickUp task. "
            "Use /clickup for it, or name a Notion page link."
        )

    task_id = pages[0] if pages else (parsed.task_refs[0] if parsed.task_refs else None)
    return LocalRequest(queries=parsed.queries, task_id=task_id)

