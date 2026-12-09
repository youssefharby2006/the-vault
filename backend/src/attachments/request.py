"""The `/attachment` command: what was asked, about which task and which file.

Three parts, all optional but the question:

    /attachment <task link or id> <attachment link or id> <question>

Several questions at once, one answer each: a list in square brackets, each
question a quoted string, comma separated. The references stay outside it.

    /attachment https://app.clickup.com/t/868j1zcc7 ["what is the Q3 lead total", "which segments were created", "who signed off"]

Which parts were given decides what is opened, exactly as ruled:

    task only            every reference on that task
    attachment only      that reference
    both                 that reference, which must be on that task
    neither              every reference the Vault holds

Every link has to be one the reference table already knows. A URL nobody has
seen on a synced task is refused, not fetched: opening arbitrary links from
inside the network with the company's credentials is the one thing this
command must not become.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Protocol

from attachments import links
from attachments.model import Reference, TaskFacts, TaskNotFound, TaskOutOfScope

log = logging.getLogger(__name__)

EXAMPLE = (
    "/attachment https://app.clickup.com/t/868j1zcc7 "
    '["what does the sheet say about Q3 leads", "who signed off"]'
)

# https://app.clickup.com/t/868j1zcc7 and https://app.clickup.com/t/36010450/PROJ-12,
# with whatever ClickUp puts after them: "copy link to comment" adds
# ?comment=<id>, and that is still the task, not a link to open. Except
# ?attachment=<id>, which is the address the reference table gives a file
# ClickUp sent no download link for: pasted back, it names that one file.
TASK_URL_RE = re.compile(
    r"^https?://app\.clickup\.com/t/(?:\d+/)?([A-Za-z0-9][A-Za-z0-9-]*)/?"
    r"(?:[?#](?!attachment=).*)?$",
    re.IGNORECASE,
)
# ClickUp's own ids: 868j1zcc7, 86caxqxvv. Digit first, a letter somewhere, so
# an ordinary word is never mistaken for one.
# Three letters and two digits at least, which every real id has (86caxqxvv,
# 868j1zcc7, 123nktjr13x). The shape alone used to be enough, and "30000ms",
# "20260913a" and "2fa12345" were taken for tasks: cut out of the question and
# used to narrow retrieval to a task that did not exist.
BARE_TASK_ID_RE = re.compile(r"^(?=(?:[^a-z]*[a-z]){3})(?=(?:\D*\d){2})\d[a-z0-9]{6,11}$")
# A workspace's own ids: PROJ-12. Taken for a task only when written as one,
# `task:PROJ-12` or inside a task link, because the bare shape is also "GPT-4"
# and "SOC-2", which were cut out of the question and used to narrow retrieval
# to a task that did not exist.
CUSTOM_TASK_ID_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}-\d{1,7}$")
# An attachment id is a uuid, usually with the file's extension on the end.
ATTACHMENT_ID_RE = re.compile(rf"^{links.UUID}(?:\.[A-Za-z0-9]{{1,8}})?$", re.IGNORECASE)

# "1." / "2)" / "-" at the start of an item is how people number their
# questions, not part of the question.
LINE_NUMBER_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+")
# The question list: from the first "[" to the last "]", across lines.
LIST_RE = re.compile(r"\[(.*)\]", re.DOTALL)
# A pasted markdown link, `[Q3 tracker](https://...)`. Its brackets are not a
# question list.
MARKDOWN_LINK_RE = re.compile(r"\[([^\[\]]*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)
QUOTED_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'')
SMART_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"})

TASK_PREFIXES = ("task:", "task=")
ATTACHMENT_PREFIXES = ("attachment:", "attachment=", "file:", "file=")
_TRAILING = ".,;:!?'\")"
_LEADING = "('\""


class AttachmentRequestError(Exception):
    """The request cannot be carried out. The message is for the person."""


@dataclass
class ParsedRequest:
    task_refs: list[str] = field(default_factory=list)
    attachment_refs: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    # Words that were neither a reference nor inside the list, when a list
    # was given. Refused rather than guessed at: they are either a question
    # that should have been in the list or a mistyped reference.
    stray: str = ""


@dataclass
class Resolved:
    queries: list[str]
    references: list[Reference]

    @property
    def query(self) -> str:
        return " / ".join(self.queries)


class ReferenceStore(Protocol):
    """What resolution needs from the reference table."""

    def known_task(self, task_id: str) -> TaskFacts | None: ...

    def references_for_task(self, task_id: str) -> list[Reference]: ...

    def find_reference(self, token: str) -> list[Reference]: ...

    def all_references(self) -> list[Reference]: ...


Refresh = Callable[[str], TaskFacts]


def _strip_prefix(token: str, prefixes: tuple[str, ...]) -> str | None:
    lowered = token.lower()
    for prefix in prefixes:
        if lowered.startswith(prefix) and len(token) > len(prefix):
            return token[len(prefix):].strip(_LEADING + _TRAILING)
    return None


def _split_list(text: str) -> tuple[str, list[str] | None]:
    """The text with the question list cut out, and the list's items."""
    # A pasted `[label](url)` is read as its link. Left as it was, its "[" was
    # the start of the list, the link vanished into it, and a command that
    # named one sheet opened every reference the Vault holds.
    text = MARKDOWN_LINK_RE.sub(lambda link: link.group(2), text)
    match = LIST_RE.search(text)
    if match is None:
        return text, None
    outside = f"{text[:match.start()]} {text[match.end():]}"
    return outside, _list_items(match.group(1))


def _list_items(inner: str) -> list[str]:
    """The questions inside the brackets.

    JSON first, because that is what the syntax is. Then quoted strings with
    either quote, for the person who typed 'single quotes'. Then bare items
    split on commas, for the person who typed none.
    """
    inner = inner.translate(SMART_QUOTES)

    items: list[str] | None = None
    try:
        data = json.loads(f"[{inner}]")
    except ValueError:
        data = None
    if isinstance(data, list) and all(isinstance(item, str) for item in data):
        items = data

    if items is None:
        quoted = QUOTED_RE.findall(inner)
        if quoted:
            items = [double or single for double, single in quoted]
        else:
            items = inner.split(",")

    return [
        LINE_NUMBER_RE.sub("", item).strip()
        for item in items
        if item and item.strip()
    ]


def parse_request(text: str) -> ParsedRequest:
    """Pull the task and attachment references out; the rest is the questions.

    With a bracketed list, the list is the questions and the references are
    whatever else the text holds. Without one, everything that is not a
    reference is the single question.
    """
    parsed = ParsedRequest()
    outside, items = _split_list(text or "")
    words: list[str] = []

    for raw in outside.split():
        explicit_task = _strip_prefix(raw, TASK_PREFIXES)
        if explicit_task:
            match = TASK_URL_RE.match(explicit_task)
            parsed.task_refs.append(match.group(1) if match else explicit_task)
            continue

        explicit_attachment = _strip_prefix(raw, ATTACHMENT_PREFIXES)
        if explicit_attachment:
            parsed.attachment_refs.append(explicit_attachment)
            continue

        token = raw.strip(_LEADING).rstrip(_TRAILING)

        if token.lower().startswith(("http://", "https://")):
            match = TASK_URL_RE.match(token)
            if match:
                parsed.task_refs.append(match.group(1))
            else:
                parsed.attachment_refs.append(token)
            continue

        if ATTACHMENT_ID_RE.match(token):
            parsed.attachment_refs.append(token)
            continue

        if BARE_TASK_ID_RE.match(token):
            parsed.task_refs.append(token)
            continue

        words.append(raw)

    if items is not None:
        parsed.queries = items
        parsed.stray = " ".join(words).strip()
    else:
        question = " ".join(words).strip()
        parsed.queries = [question] if question else []

    return parsed


def resolve(
    text: str,
    *,
    store: ReferenceStore,
    refresh: Refresh | None = None,
) -> Resolved:
    """Turn the command into the references to open, or refuse with a reason.

    `refresh` re-reads a named task from ClickUp and brings its references up
    to date before they are read, so a file attached since the last poll is
    found. Without it (no token configured) the table is the whole truth.
    """
    parsed = parse_request(text)

    if not parsed.queries:
        raise AttachmentRequestError(
            f"Ask something about the attachment, for example: {EXAMPLE}"
        )

    if parsed.stray:
        raise AttachmentRequestError(
            f"Could not place {parsed.stray!r}: put every question inside the "
            "list, and only task or attachment references outside it."
        )

    if len(parsed.task_refs) > 1:
        raise AttachmentRequestError(
            "One task at a time: name a single task link or id."
        )

    task: TaskFacts | None = None

    if parsed.task_refs:
        task_id = parsed.task_refs[0]

        if CUSTOM_TASK_ID_RE.match(task_id):
            # ClickUp looks a custom id up only when asked with custom_task_ids
            # and the team id, and the live read does not ask that way, so it
            # would call the task missing or ClickUp down. The table cannot
            # match it either: it is keyed on ClickUp's own id.
            raise AttachmentRequestError(
                f"{task_id} is a custom task id, and The Vault can only look a "
                "task up by ClickUp's own id. Name the task by that id, such as "
                "868j1zcc7."
            )

        task = store.known_task(task_id)

        if refresh is not None:
            try:
                task = refresh(task_id)
            except TaskNotFound:
                raise AttachmentRequestError(
                    f"{task_id} is not a task this workspace can see. "
                    "Check the link or id."
                ) from None
            except TaskOutOfScope as err:
                raise AttachmentRequestError(
                    f"Task {task_id} is in a list The Vault does not read ({err})."
                ) from None
            except Exception as err:
                # An outage says nothing about the task. What the table holds
                # is still the truth as of the last poll.
                log.warning("could not refresh task %s live: %s", task_id, err)
                if task is None:
                    raise AttachmentRequestError(
                        f"Could not verify task {task_id}: ClickUp is unreachable "
                        "and The Vault has no record of it."
                    ) from None
        elif task is None:
            raise AttachmentRequestError(
                f"The Vault has no record of task {task_id}, and no ClickUp token "
                "is configured to look it up."
            )

    references: list[Reference] = []

    if parsed.attachment_refs:
        for token in parsed.attachment_refs:
            found = store.find_reference(token)

            if task is not None:
                on_task = [item for item in found if item.task_id == task.task_id]
                if not on_task:
                    # A workspace Doc row has no task, so it is on no task.
                    elsewhere = [item for item in found if item.task_id]
                    if elsewhere:
                        raise AttachmentRequestError(
                            f"{token} is on task {elsewhere[0].task_id}, not on "
                            f"{task.task_id}."
                        )
                    have = store.references_for_task(task.task_id)
                    listing = "; ".join(item.label for item in have) or "nothing"
                    raise AttachmentRequestError(
                        f"{token} is not on task {task.task_name or task.task_id}. "
                        f"That task has: {listing}."
                    )
                found = on_task

            if not found:
                raise AttachmentRequestError(
                    f"The Vault has no record of {token}. Only files and links "
                    "found on a synced task, and ClickUp Docs, can be opened."
                )

            live = [item for item in found if item.removed_at is None]
            if not live:
                gone = found[0]
                when = gone.removed_at.date().isoformat() if gone.removed_at else "an earlier poll"
                where = f"from task {gone.task_id}" if gone.task_id else "from ClickUp"
                raise AttachmentRequestError(
                    f"{gone.label} was removed {where} on {when} "
                    "and can no longer be opened."
                )

            references.extend(live)

    elif task is not None:
        references = store.references_for_task(task.task_id)
        if not references:
            raise AttachmentRequestError(
                f"Task {task.task_name or task.task_id} has no attachments or "
                "links on record."
            )

    else:
        references = store.all_references()
        if not references:
            raise AttachmentRequestError(
                "The Vault has no attachments on record yet. The ClickUp poll "
                "fills the list."
            )

    # The same file linked from two tasks is opened once.
    unique: dict[str, Reference] = {}
    for item in references:
        unique.setdefault(item.url, item)

    return Resolved(queries=list(parsed.queries), references=list(unique.values()))
