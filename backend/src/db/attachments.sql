\set ON_ERROR_STOP on

-- Every file and link a task carries, as references. Nothing here is text
-- from the file and nothing is embedded: a row says "this task has this
-- attachment, here is where", and `/attachment` is what opens one on request.
--
-- Keyed on the task, as asked, so "everything on task X" is one indexed read.
-- A link found in the description or in a comment is scoped to its task
-- (`link:` ids hash the task id in), so the same sheet on two tasks is two
-- rows and each task's list is complete on its own.
--
-- A reference the task no longer carries is marked, never deleted. An answer
-- can then say "that file was removed on the 3rd" instead of pretending it
-- never existed, and a task ClickUp cannot show right now (an outage, not a
-- deletion) keeps its rows untouched (FR-25).
--
-- The one exception to "keyed on the task": every ClickUp Doc the workspace
-- lists also has a row of its own, `found_in = 'workspace'` with an empty
-- task_id, so a Doc no task links to can be opened by its link.
CREATE TABLE IF NOT EXISTS task_attachments (
    reference_id     text        PRIMARY KEY,
    task_id          text        NOT NULL,
    task_url         text        NOT NULL,
    task_name        text        NOT NULL DEFAULT '',
    list_id          text        NOT NULL DEFAULT '',
    list_name        text        NOT NULL DEFAULT '',
    -- `file` is an upload ClickUp hosts; `link` is anything else.
    kind             text        NOT NULL,
    -- clickup, clickup_app, clickup_doc, google_sheets, google_docs,
    -- google_slides, google_drive, hubspot_app, loom, figma, web. Decided from
    -- the host, because ClickUp's own `source` field on an attachment is
    -- undocumented.
    provider         text        NOT NULL DEFAULT '',
    title            text        NOT NULL DEFAULT '',
    -- Normalised: no signature, no fragment, one spelling per resource.
    url              text        NOT NULL,
    extension        text        NOT NULL DEFAULT '',
    mimetype         text        NOT NULL DEFAULT '',
    size_bytes       bigint      NOT NULL DEFAULT 0,
    -- attachments (ClickUp's list), description, comment, or workspace (a
    -- ClickUp Doc from the workspace listing, with no task).
    found_in         text        NOT NULL,
    comment_id       text        NOT NULL DEFAULT '',
    first_seen       timestamptz NOT NULL DEFAULT now(),
    last_seen        timestamptz NOT NULL DEFAULT now(),
    removed_at       timestamptz,
    last_opened_at   timestamptz,
    last_open_status text        NOT NULL DEFAULT '',
    CONSTRAINT task_attachments_kind_check
        CHECK (kind IN ('file', 'link')),
    CONSTRAINT task_attachments_found_in_check
        CHECK (found_in IN ('attachments', 'description', 'comment', 'workspace'))
);

-- A table created before workspace Docs has the three-value check.
ALTER TABLE task_attachments DROP CONSTRAINT IF EXISTS task_attachments_found_in_check;
ALTER TABLE task_attachments ADD CONSTRAINT task_attachments_found_in_check
    CHECK (found_in IN ('attachments', 'description', 'comment', 'workspace'));

-- The cleanup's miss counter, for a task that has references and nothing in
-- the inventory: reopened (which empties the index) and then deleted. Its
-- counters cannot live on inventory rows it no longer has, and without them
-- nothing ever checked it again, so its references stayed live and openable
-- for a task that did not exist. Same rule as the inventory's (FR-25).
ALTER TABLE task_attachments ADD COLUMN IF NOT EXISTS consecutive_missing integer NOT NULL DEFAULT 0;
ALTER TABLE task_attachments ADD COLUMN IF NOT EXISTS first_missing_at timestamptz;

-- Which connector wrote the row. The Notion connector shares this table by
-- ruling (one reference table for every source) and fills the task columns
-- with a page's id, link, title and parent. Each connector's sweeps filter on
-- this, so a Notion page id is never asked of ClickUp and counted as a
-- deleted task after three 404s. Rows that predate the column are ClickUp's.
ALTER TABLE task_attachments ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'clickup';

-- "Everything on this task", which is what the command and the diff both read.
CREATE INDEX IF NOT EXISTS task_attachments_task_idx
    ON task_attachments (task_id, first_seen)
    WHERE removed_at IS NULL;

-- A pasted link resolves by its normalised URL.
CREATE INDEX IF NOT EXISTS task_attachments_url_idx
    ON task_attachments (url);

-- "Every attachment", newest first, for a question with no task named.
CREATE INDEX IF NOT EXISTS task_attachments_live_idx
    ON task_attachments (last_seen DESC)
    WHERE removed_at IS NULL;
