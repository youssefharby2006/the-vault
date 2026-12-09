"""Slash commands that choose which corpus a question reads.

A command is resolved once, here, before the graph runs, and the answer travels
through the state as a plain string. Nothing downstream reinterprets it and no
model decides it, which is what keeps the flow fixed and auditable (FR-16).

Only the corpus is selectable. A command cannot change how an answer is built,
what gets cited, or whether the external path runs.
"""

from __future__ import annotations

from typing import Final

# The command a person types, and the corpus it selects.
#
# Every command has one shape: an optional task link or id, an optional
# attachment link (only `/attachment` takes one), then the question, or a
# bracketed list of questions that get one answer each.
#
# `/comments` reads the task discussions: what was chased, what the client
# said, why a decision went the way it did. That lives in `task_comments`,
# apart from the documentation, because blending the two would put chatter in
# front of an article for every ordinary question. It was `/work` until
# 2026-09-07. The old name is still accepted, because a remembered command
# that stopped being recognised would fall through to the corpus path and
# take a question about client work to the planner.
#
# `/attachment` reads what a task links to: the sheet in the brief, the report
# in the thread. Nothing of that is indexed; the references are, and the ones
# the question names are opened, read and answered from on this machine, for
# this question only. It never falls back to the corpus either.
#
# `/clickup` reads the task documents: the descriptions and the reports
# uploaded to closed tasks. A task narrows it to that task; without one it
# reads every task.
#
# `/notion` is `/clickup` for Notion: the finished pages and the files
# uploaded to them, in the same table under their own collection. A page link
# narrows it to that page. `/comments` reads Notion's page discussions beside
# ClickUp's task threads; a task or a page link narrows it to that one.
# `/docs` searches both configured document collections in one ranking.
COMMANDS: Final[dict[str, str]] = {
    "/comments": "comments",
    "/work": "comments",
    "/clickup": "clickup",
    "/notion": "notion",
    "/docs": "docs",
    "/attachment": "attachments",
    "/attachments": "attachments",
}

DEFAULT_SOURCE: Final[str] = "documents"

# What each source is called back to the person, in an error or a hint.
COMMAND_NAMES: Final[dict[str, str]] = {
    "comments": "/comments",
    "clickup": "/clickup",
    "notion": "/notion",
    "docs": "/docs",
    "attachments": "/attachment",
}

# Sources whose text never leaves the machine. Everything from ClickUp is
# client work, and the ruling (2026-09-06) is that no model outside this
# machine reads it: no planner, no evaluator, no web fallback, no keyword
# expansion through the Claude CLI. Notion is the company's own workspace and
# takes the same path, so its pages are never judged by the corpus evaluator
# either. The graph gives these their own path, from retrieval or the opened
# file straight to the local writer, and the transcript keeps their turns out
# of the history the planner is shown.
LOCAL_SOURCES: Final[frozenset[str]] = frozenset(
    {"comments", "clickup", "notion", "docs", "attachments"}
)

# Sources that are not a table. `attachments` opens what the question names,
# on request, and never reads an index; the retriever has no table for it and
# must not, or a question with no command could stumble into client files.
ON_REQUEST_SOURCES: Final[frozenset[str]] = frozenset({"attachments"})

# Local sources that are a table: retrieved, never opened. They take the
# same request shape as `/attachment` minus the attachment link, parsed by
# orchestration.local_request.
TABLE_SOURCES: Final[frozenset[str]] = LOCAL_SOURCES - ON_REQUEST_SOURCES

# Sources whose turns the planner may be shown as history. The planner is a
# Claude call, so a turn from a local source, the question or its answer, is
# never handed to it: the answer was written from ClickUp work and the
# question names the task. Derived from the same registry as the routing so
# the two cannot disagree. A turn recorded with no source at all is treated
# as local as well (conversations.service.history_for_prompt), because
# guessing wrong there is client work leaving the machine.
PLANNER_SOURCES: Final[frozenset[str]] = (
    frozenset({DEFAULT_SOURCE, *COMMANDS.values()}) - LOCAL_SOURCES
)


def parse_command(question: str) -> tuple[str, str]:
    """Split a question into its text and the corpus it should read.

    Returns (question, source). An unrecognised leading slash is left alone and
    treated as part of the question: somebody asking about "/api/v2 endpoints"
    is asking a normal question, and silently eating the first word would give
    them an answer to something they did not ask.
    """
    text = (question or "").strip()
    if not text.startswith("/"):
        return text, DEFAULT_SOURCE

    # Any whitespace ends the command. Splitting on a space alone sent
    # "/clickup" followed by a newline or a tab down the corpus path, where the
    # planner, the evaluator and the web search read the ClickUp question.
    parts = text.split(None, 1)
    head = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    source = COMMANDS.get(head.lower())

    if source is None:
        return text, DEFAULT_SOURCE

    return rest.strip(), source
