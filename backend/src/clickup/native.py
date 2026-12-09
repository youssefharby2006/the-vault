"""A task's native fields, rendered for the indexed page and the metadata.

The ingestion guide's quick reference answers "who built it" from `assignees`
(there is no executor field), "how long" from `time_spent`, "how big was it
meant to be" from `time_estimate`, and "when" from the dates. None of that was
indexed: only the description, the thread and the custom fields were, so a
consultant asking who did the Classera migration got the brief and not the
name. Every value here is a native field on the task object, which the gateway
serves in full.

Rendered into the page header, beside the custom fields, for the same reason
they are: retrieval scores against the content and the model sees the chunk,
not the row. A checklist is different: it is content, not a header line, and
goes after the description as its own section, ticked items marked, because
"Create the enrollment trigger [x]" is a record of what was done.

Never rendered: emails (the same choice `fields._people` makes), watchers (the
account side, four or more names that did no work), and a zero. A task with no
logged time has no `Logged` line rather than `Logged: 0 h`, so the keyword half
does not see every document say the same thing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from clickup.model import Task

MS_PER_HOUR = 3_600_000


def _date(epoch_ms: int) -> str:
    if not epoch_ms:
        return ""
    try:
        return datetime.fromtimestamp(epoch_ms / 1000, tz=UTC).date().isoformat()
    except (ValueError, OSError, OverflowError):
        return ""


def hours(epoch_ms: int) -> float:
    """Milliseconds as hours, to one decimal. 10800000 is 3.0."""
    return round(epoch_ms / MS_PER_HOUR, 1) if epoch_ms > 0 else 0.0


def header_lines(task: Task) -> list[str]:
    """The `Name: value` lines for the fields the task actually has."""
    lines: list[str] = []
    if task.assignees:
        lines.append(f"Assignees: {', '.join(task.assignees)}")
    if task.priority:
        lines.append(f"Priority: {task.priority}")
    if task.tags:
        lines.append(f"Tags: {', '.join(task.tags)}")
    created = _date(task.date_created)
    if created:
        lines.append(f"Created: {created}")
    due = _date(task.due_date)
    if due:
        lines.append(f"Due: {due}")
    closed = _date(task.date_closed)
    if closed:
        lines.append(f"Closed: {closed}")
    # Tested on the rounded hours, not the raw ms: two minutes logged rounds
    # to 0.0 and would print "Logged: 0 h", the line this module promises
    # never to write.
    if hours(task.time_estimate_ms) > 0:
        lines.append(f"Estimated: {hours(task.time_estimate_ms):g} h")
    if hours(task.time_spent_ms) > 0:
        lines.append(f"Logged: {hours(task.time_spent_ms):g} h")
    return lines


def checklist_section(task: Task) -> str:
    """The task's checklists as markdown, or "" when it has none with items."""
    blocks: list[str] = []
    for checklist in task.checklists:
        if not checklist.items:
            continue
        lines = [f"## Checklist: {checklist.name}" if checklist.name else "## Checklist", ""]
        lines += [
            f"- [{'x' if item.resolved else ' '}] {item.name}" for item in checklist.items
        ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def metadata(task: Task) -> dict[str, Any]:
    """The same fields for the chunk metadata, only those the task has.

    Hours as numbers and dates as ISO strings, so a future filter ("what did
    we log on this client in Q3") reads them without parsing the header.
    """
    out: dict[str, Any] = {}
    if task.assignees:
        out["clickup_assignees"] = list(task.assignees)
    if task.priority:
        out["clickup_priority"] = task.priority
    if task.tags:
        out["clickup_tags"] = list(task.tags)
    for key, epoch_ms in (
        ("clickup_date_created", task.date_created),
        ("clickup_due_date", task.due_date),
        ("clickup_date_closed", task.date_closed),
    ):
        value = _date(epoch_ms)
        if value:
            out[key] = value
    if hours(task.time_estimate_ms) > 0:
        out["clickup_time_estimate_hours"] = hours(task.time_estimate_ms)
    if hours(task.time_spent_ms) > 0:
        out["clickup_time_spent_hours"] = hours(task.time_spent_ms)
    if any(checklist.items for checklist in task.checklists):
        out["clickup_checklist_items"] = sum(len(c.items) for c in task.checklists)
        out["clickup_checklist_resolved"] = sum(
            1 for c in task.checklists for item in c.items if item.resolved
        )
    return out
