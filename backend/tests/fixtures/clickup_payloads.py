"""Real task payloads, captured from the workspace on 2026-08-25.

Trimmed to the fields the connector reads; every value is as ClickUp returned it.
Kept as fixtures rather than invented, because the two things that caught this
implementation out were both facts about real data: `cancelled` carries status
type `done`, and a nested subtask arrives with `list` set to null.
"""

# SOLVE Industrial. Terminal status is `Closed`, type `closed`. Rich markdown
# description, and a PNG attachment the connector should ignore.
CLOSED_WITH_CONTENT = {
    "id": "868ku3qc7",
    "name": "Connect the Existing Checklist Download Link to the Gate Form in HubSpot",
    "url": "https://app.clickup.com/t/868ku3qc7",
    "status": {"status": "Closed", "type": "closed"},
    "list": {"id": "901114350885", "name": "SOLVE Industrial Motion Group | Gated Checklist Form"},
    "folder": {"id": "90117763845", "name": "BLUESM"},
    "space": {"id": "90114062597"},
    "parent": None,
    "date_updated": "1787234138869",
    "date_closed": "1787231743288",
    "markdown_description": (
        "## Objective\n\n"
        "Wire the existing checklist link so that clicking it opens the gate form "
        "instead of going straight to the file. This is what actually closes the "
        "gap between the asset being public and the asset being gated.\n\n"
        "### Requirements\n\n"
        "*   Identify the page and the specific button or link that currently "
        "points at the checklist file\n"
        "*   Set the pop-up form to trigger on that click, so the current path to "
        "the checklist now runs through the form\n"
        "*   Leave the existing link text, styling, and placement unchanged; only "
        "the behaviour on click changes\n"
        "*   Verify the tracking code is live on the host page before wiring the "
        "trigger; if it is not, installing it becomes a dependency\n\n"
        "## Acceptance Criteria\n\n"
        "*   Clicking the checklist link on the host page opens the gate form "
        "rather than the file\n"
        "*   Submitting a valid email releases the checklist file to the visitor\n"
        "*   The behaviour is confirmed on both desktop and mobile\n"
        "*   No other link or button on the host page has changed behaviour\n"
    ),
    "attachments": [
        {
            "id": "3c0bb85f-7bac-4f75-8276-6a44bfa45c29.png",
            "title": "Screenshot 2026-08-20 at 3.59.34 PM.png",
            "extension": "png",
            "mimetype": "image/png",
            "size": 460247,
            "date": "1787230826348",
        }
    ],
}

# FMS Website Build. Terminal status here is named `done`, type `done`, and the
# list also has a separate `Closed` of type `closed`. The tree carries no
# description at all.
PARENT_DONE_TYPE = {
    "id": "868hrw2mr",
    "name": "FMS// Hubspot Site Build",
    "url": "https://app.clickup.com/t/868hrw2mr",
    "status": {"status": "done", "type": "done"},
    "list": {"id": "901113303650", "name": "FMS Website Build"},
    "folder": {"id": "90117705227", "name": "FMS"},
    "space": {"id": "90113837328"},
    "parent": None,
    "date_updated": "1787085427917",
    "date_closed": None,
    "description": "",
    "attachments": [],
}

# The same subtask fetched as a top-level task: `list` is populated.
SUBTASK_TOP_LEVEL = {
    "id": "868jbz9qz",
    "name": "Launch",
    "url": "https://app.clickup.com/t/868jbz9qz",
    "status": {"status": "done", "type": "done"},
    "list": {"id": "901113303650", "name": "FMS Website Build"},
    "folder": {"id": "90117705227", "name": "FMS"},
    "space": {"id": "90113837328"},
    "parent": "868hrw2mr",
    "date_updated": "1787085437801",
    "date_closed": None,
    "description": "",
    "attachments": [],
}

# The same subtask as it appears nested inside the parent's `subtasks` array:
# list, folder and space are all null. The poller never reads this shape, but
# nothing should crash if it ever does.
SUBTASK_NESTED = {
    "id": "868jbz9qz",
    "name": "Launch",
    "url": "https://app.clickup.com/t/868jbz9qz",
    "status": {"status": "done", "type": "done"},
    "list": None,
    "folder": None,
    "space": None,
    "parent": "868hrw2mr",
    "date_updated": "1787085437801",
    "date_closed": None,
    "description": "",
}

# The statuses two different lists in this workspace actually expose.
SOLVE_STATUSES = [
    ("processing", "open"), ("to start", "unstarted"), ("on hold", "custom"),
    ("blocked", "custom"), ("in progress", "custom"), ("revisions", "custom"),
    ("qa", "done"), ("client qa", "done"), ("cancelled", "done"),
    ("Closed", "closed"),
]

FMS_STATUSES = [
    ("to do", "open"), ("in progress", "custom"), ("qa (client)", "custom"),
    ("qa (internal)", "custom"), ("hold (client)", "custom"),
    ("hold (internal)", "custom"), ("done", "done"), ("Closed", "closed"),
]
