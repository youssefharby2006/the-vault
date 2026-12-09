"""Native task fields: parsed, rendered, and never the wrong ones (2026-09-22).

The ingestion guide's quick reference answers "who built it" from assignees
and "how long" from time_spent. Value shapes here are ClickUp's own, as the
gateway's `raw` object carries them. No network, no database.
"""

from __future__ import annotations

from clickup import native
from clickup.model import Task

from test_clickup_model import task_payload


def rich_task(**over):
    payload = task_payload(
        assignees=[
            {"id": 1, "username": "Tanya", "email": "tanya@example.com"},
            {"id": 2, "username": "Omar", "email": "omar@example.com"},
        ],
        watchers=[{"id": 3, "username": "Account Lead"}],
        priority={"id": "2", "priority": "high", "color": "#ffcc00"},
        tags=[{"name": "migration"}, {"name": "q3"}],
        date_created="1787000000000",
        due_date="1787500000000",
        date_closed="1787241056606",
        time_estimate=10800000,
        time_spent="1800000",
        checklists=[
            {
                "name": "Launch",
                "items": [
                    {"name": "Create the enrollment trigger", "resolved": True},
                    {"name": "Client sign-off", "resolved": False},
                ],
            }
        ],
    )
    payload.update(over)
    return Task.parse(payload)


class TestParsing:
    def test_assignees_are_usernames_never_emails(self):
        task = rich_task()
        assert task.assignees == ("Tanya", "Omar")
        assert "example.com" not in " ".join(task.assignees)

    def test_priority_tags_times_and_dates(self):
        task = rich_task()
        assert task.priority == "high"
        assert task.tags == ("migration", "q3")
        assert task.time_estimate_ms == 10_800_000
        assert task.time_spent_ms == 1_800_000
        assert task.date_closed == 1787241056606

    def test_a_null_priority_and_missing_fields_parse(self):
        task = Task.parse(task_payload(priority=None))
        assert task.priority == "" and task.assignees == () and task.checklists == ()

    def test_checklist_items_keep_their_ticks(self):
        (checklist,) = rich_task().checklists
        assert checklist.name == "Launch"
        assert [(i.name, i.resolved) for i in checklist.items] == [
            ("Create the enrollment trigger", True),
            ("Client sign-off", False),
        ]


class TestRendering:
    def test_header_lines_cover_the_quick_reference(self):
        lines = native.header_lines(rich_task())
        assert "Assignees: Tanya, Omar" in lines
        assert "Priority: high" in lines
        assert "Tags: migration, q3" in lines
        assert "Estimated: 3 h" in lines
        assert "Logged: 0.5 h" in lines
        assert any(line.startswith("Closed: 2026-") for line in lines)

    def test_watchers_and_zeroes_are_not_rendered(self):
        lines = native.header_lines(Task.parse(task_payload(time_spent=0)))
        assert not any(line.startswith(("Logged", "Watchers", "Assignees")) for line in lines)

    def test_the_checklist_becomes_a_ticked_section(self):
        section = native.checklist_section(rich_task())
        assert section.startswith("## Checklist: Launch")
        assert "- [x] Create the enrollment trigger" in section
        assert "- [ ] Client sign-off" in section

    def test_metadata_is_typed_and_only_what_exists(self):
        meta = native.metadata(rich_task())
        assert meta["clickup_assignees"] == ["Tanya", "Omar"]
        assert meta["clickup_time_spent_hours"] == 0.5
        assert meta["clickup_time_estimate_hours"] == 3.0
        assert meta["clickup_checklist_items"] == 2
        assert meta["clickup_checklist_resolved"] == 1
        assert "clickup_priority" not in native.metadata(Task.parse(task_payload()))


class TestRounding:
    def test_minutes_that_round_to_zero_hours_are_not_rendered(self):
        task = Task.parse(task_payload(time_spent="120000", time_estimate=60000))
        lines = native.header_lines(task)
        assert not any(line.startswith(("Logged", "Estimated")) for line in lines)
        assert "clickup_time_spent_hours" not in native.metadata(task)

    def test_six_minutes_is_a_tenth_of_an_hour(self):
        task = Task.parse(task_payload(time_spent="360000"))
        assert "Logged: 0.1 h" in native.header_lines(task)
