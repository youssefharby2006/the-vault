"""The reference table: what each task carries, and whether it still does.

Keyed on the task. Every query here is either "what is on task X", "which row
is this link", or "everything", and the poll's diff is the only writer.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
import psycopg.rows

from attachments import links
from attachments.model import Reference, ReferenceDiff, TaskFacts
from ingestion_pipeline.load_embeddings import DEFAULT_DSN
from ingestion_pipeline.retry import is_transient_db, with_retries

log = logging.getLogger(__name__)

COLUMNS = (
    "reference_id, task_id, task_url, task_name, list_id, list_name, kind, provider, "
    "title, url, extension, mimetype, size_bytes, found_in, comment_id, origin, "
    "first_seen, last_seen, removed_at, last_open_status"
)


def dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


# Every task column follows the reference, task_id included. A row that met
# its id under another task used to keep the old task_id beside the new task's
# name: missing from the new task's list, refused as "on task A", and flipped
# between live and removed as the two tasks were polled. An upsert follows a
# live read of the task, so a miss count the row carried is stale.
UPSERT_SQL = """
INSERT INTO task_attachments (
    reference_id, task_id, task_url, task_name, list_id, list_name, kind, provider,
    title, url, extension, mimetype, size_bytes, found_in, comment_id, origin
)
VALUES (
    %(reference_id)s, %(task_id)s, %(task_url)s, %(task_name)s, %(list_id)s,
    %(list_name)s, %(kind)s, %(provider)s, %(title)s, %(url)s, %(extension)s,
    %(mimetype)s, %(size_bytes)s, %(found_in)s, %(comment_id)s, %(origin)s
)
ON CONFLICT (reference_id) DO UPDATE SET
    task_id    = EXCLUDED.task_id,
    task_url   = EXCLUDED.task_url,
    task_name  = EXCLUDED.task_name,
    list_id    = EXCLUDED.list_id,
    list_name  = EXCLUDED.list_name,
    kind       = EXCLUDED.kind,
    provider   = EXCLUDED.provider,
    title      = EXCLUDED.title,
    url        = EXCLUDED.url,
    extension  = EXCLUDED.extension,
    mimetype   = EXCLUDED.mimetype,
    size_bytes = EXCLUDED.size_bytes,
    found_in   = EXCLUDED.found_in,
    comment_id = EXCLUDED.comment_id,
    origin     = EXCLUDED.origin,
    last_seen  = now(),
    removed_at = NULL,
    consecutive_missing = 0,
    first_missing_at    = NULL
RETURNING (xmax = 0) AS inserted, (removed_at IS NULL) AS live
"""

# The half of "updates are handled" that matters: anything the task carried
# last time and not this time is marked. Rows found in comments are only
# marked when the comments were actually read this pass, because a thread
# that could not be fetched says nothing about whether its links are gone.
REMOVE_MISSING_SQL = """
UPDATE task_attachments
   SET removed_at = now()
 WHERE task_id = %(task_id)s
   AND removed_at IS NULL
   AND NOT (reference_id = ANY(%(keep)s))
   AND (found_in <> 'comment' OR %(comments_seen)s)
   AND found_in <> 'workspace'
RETURNING reference_id
"""

FOR_TASK_SQL = f"""
SELECT {COLUMNS}
  FROM task_attachments
 WHERE task_id = %(task_id)s
   AND removed_at IS NULL
 ORDER BY first_seen, reference_id
"""

ALL_LIVE_SQL = f"""
SELECT {COLUMNS}
  FROM task_attachments
 WHERE removed_at IS NULL
 ORDER BY last_seen DESC, task_id, first_seen, reference_id
"""

FIND_SQL = f"""
SELECT {COLUMNS}
  FROM task_attachments
 WHERE reference_id = %(token)s
    OR url = %(url)s
    OR (%(prefix)s <> '' AND reference_id LIKE %(prefix)s)
 ORDER BY (removed_at IS NULL) DESC, last_seen DESC, reference_id
"""

TASK_SQL = """
SELECT DISTINCT ON (task_id) task_id, task_url, task_name, list_id, list_name
  FROM task_attachments
 WHERE task_id = %(task_id)s
 ORDER BY task_id, last_seen DESC
"""

# Not the workspace Doc rows. They belong to the Doc listing, which counts
# their misses itself; a task path re-reading, counting or deleting them would
# fight it (a Doc ClickUp attaches to a task carries that task's id).
# One connector's rows only: the table is shared with the Notion connector,
# whose page ids must never be re-read as ClickUp tasks (or the reverse).
KNOWN_TASKS_SQL = (
    "SELECT DISTINCT task_id FROM task_attachments "
    "WHERE found_in <> 'workspace' AND origin = %(origin)s ORDER BY task_id"
)

# The Docs a task links: those rows, with their task id and link, are the
# Docs' references, so the listing gives them no task-less row.
LINKED_DOC_URLS_SQL = """
SELECT DISTINCT url
  FROM task_attachments
 WHERE provider = 'clickup_doc'
   AND found_in <> 'workspace'
   AND removed_at IS NULL
"""

DROP_LINKED_DOCS_SQL = """
DELETE FROM task_attachments
 WHERE found_in = 'workspace'
   AND url = ANY(%(urls)s)
"""

# A live Doc a complete listing did not return: one confirmed miss. Stamped
# once, because the 72 hours run from when it vanished (FR-25).
RECORD_DOC_MISS_SQL = """
UPDATE task_attachments
   SET consecutive_missing = consecutive_missing + 1,
       first_missing_at = COALESCE(first_missing_at, now())
 WHERE found_in = 'workspace'
   AND removed_at IS NULL
   AND NOT (reference_id = ANY(%(seen)s))
RETURNING reference_id, consecutive_missing, first_missing_at
"""

DELETE_DOCS_SQL = """
DELETE FROM task_attachments
 WHERE found_in = 'workspace'
   AND reference_id = ANY(%(ids)s)
RETURNING reference_id
"""

MARK_OPENED_SQL = """
UPDATE task_attachments
   SET last_opened_at = now(),
       last_open_status = %(status)s
 WHERE reference_id = %(reference_id)s
"""


def _run(description: str, operation):
    return with_retries(operation, description=description, should_retry=is_transient_db)


def _references(
    description: str, sql: str, params: dict[str, Any] | None, url: str | None
) -> list[Reference]:
    """One SELECT of reference rows, as references."""

    def run() -> list[Reference]:
        with psycopg.connect(url or dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                cur.execute(sql, params)
                return [Reference(**row) for row in cur.fetchall()]

    return _run(description, run)


def _delete_returning_titles(
    description: str, sql: str, params: dict[str, Any], url: str | None
) -> list[str]:
    """One DELETE ... RETURNING title, committed. Returns the titles."""

    def run() -> list[str]:
        with psycopg.connect(url or dsn()) as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            titles = [row[0] for row in cur.fetchall()]
            conn.commit()
            return titles

    return _run(description, run)


def sync_task(
    task: TaskFacts,
    references: list[Reference],
    *,
    comments_seen: bool,
    url: str | None = None,
    origin: str = "clickup",
) -> ReferenceDiff:
    """Make the table say exactly what this task carries now.

    One transaction: every reference is inserted or refreshed, then whatever
    the task had before and does not have now is marked removed. A reference
    that was removed and has come back is simply live again; its history is
    the row's timestamps.

    `origin` names the connector writing: a Notion page is a "task" here in
    the sense that its id fills the task columns, and its rows are stamped so
    each connector's sweeps see only their own.
    """
    keep = [reference.reference_id for reference in references]

    def run() -> ReferenceDiff:
        diff = ReferenceDiff()
        with psycopg.connect(url or dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                for reference in references:
                    if _upsert(cur, task, reference, origin=origin):
                        diff.added += 1
                    else:
                        diff.kept += 1

                cur.execute(
                    REMOVE_MISSING_SQL,
                    {"task_id": task.task_id, "keep": keep, "comments_seen": comments_seen},
                )
                diff.removed = len(cur.fetchall())
            conn.commit()
        return diff

    return _run(f"sync references {task.task_id}", run)


@dataclass(frozen=True)
class DocMiss:
    """A live Doc a complete listing did not return, and its count so far."""

    reference_id: str
    misses: int
    first_missing: datetime | None


def sync_workspace_docs(
    references: list[Reference],
    *,
    listed: bool,
    url: str | None = None,
) -> tuple[ReferenceDiff, list[DocMiss]]:
    """Bring the rows of Docs no task links to up to date with one listing.

    Every listed Doc no task links is written, which also clears its misses;
    a Doc a task has started linking loses its row to the task's. Only when
    `listed` (a complete listing that held at least one Doc) does a live row
    the listing did not return count one miss, and the caller decides from
    the counts what is confirmed gone (FR-25). An empty listing is likelier
    wrong than true, so it counts nothing.
    """
    seen = [reference.reference_id for reference in references]

    def run() -> tuple[ReferenceDiff, list[DocMiss]]:
        diff = ReferenceDiff()
        missing: list[DocMiss] = []
        with psycopg.connect(url or dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                cur.execute(LINKED_DOC_URLS_SQL)
                linked = {row["url"] for row in cur.fetchall()}

                for reference in references:
                    if reference.url in linked:
                        continue
                    # Empty, but for a Doc ClickUp attaches to a task itself.
                    facts = TaskFacts(
                        task_id=reference.task_id,
                        task_url=reference.task_url,
                        task_name=reference.task_name,
                        list_id=reference.list_id,
                        list_name=reference.list_name,
                    )
                    if _upsert(cur, facts, reference):
                        diff.added += 1
                    else:
                        diff.kept += 1

                if linked:
                    cur.execute(DROP_LINKED_DOCS_SQL, {"urls": sorted(linked)})

                if listed:
                    cur.execute(RECORD_DOC_MISS_SQL, {"seen": seen})
                    missing = [
                        DocMiss(
                            row["reference_id"],
                            int(row["consecutive_missing"]),
                            row["first_missing_at"],
                        )
                        for row in cur.fetchall()
                    ]
            conn.commit()
        return diff, missing

    return _run("sync workspace docs", run)


def delete_workspace_docs(reference_ids: list[str], *, url: str | None = None) -> list[str]:
    """Delete workspace Doc rows confirmed gone. Returns the ids that went.

    Outright, like the rows of a task ClickUp no longer has: nothing will ask
    about a Doc that does not exist. A task that still links it keeps that
    link's own row, like a link to any other deleted file.
    """

    def run() -> list[str]:
        with psycopg.connect(url or dsn()) as conn, conn.cursor() as cur:
            cur.execute(DELETE_DOCS_SQL, {"ids": list(reference_ids)})
            deleted = [row[0] for row in cur.fetchall()]
            conn.commit()
            return deleted

    return _run("delete confirmed-gone docs", run)


def _upsert(cur, task: TaskFacts, reference: Reference, *, origin: str = "clickup") -> bool:
    """Insert or refresh one row under `task`. Returns whether it was new."""
    cur.execute(
        UPSERT_SQL,
        {
            "origin": origin,
            "reference_id": reference.reference_id,
            "task_id": task.task_id,
            "task_url": task.task_url,
            "task_name": task.task_name,
            "list_id": task.list_id,
            "list_name": task.list_name,
            "kind": reference.kind,
            "provider": reference.provider,
            "title": reference.title,
            "url": reference.url,
            "extension": reference.extension,
            "mimetype": reference.mimetype,
            "size_bytes": reference.size_bytes,
            "found_in": reference.found_in,
            "comment_id": reference.comment_id,
        },
    )
    row = cur.fetchone()
    return bool(row and row["inserted"])


def references_for_task(task_id: str, *, url: str | None = None) -> list[Reference]:
    """Everything the task carries now, oldest first."""
    return _references(f"references for {task_id}", FOR_TASK_SQL, {"task_id": task_id}, url)


def all_references(*, url: str | None = None) -> list[Reference]:
    """Every live reference in the workspace, most recently seen first."""
    return _references("all references", ALL_LIVE_SQL, None, url)


def find_reference(token: str, *, url: str | None = None) -> list[Reference]:
    """The rows a pasted link or id refers to, live ones first.

    Removed rows are returned too, so the caller can say a file was removed
    rather than that it never existed. The same URL on several tasks is several
    rows; the caller decides what to do with that.
    """
    token = token.strip()
    normalized = links.normalize_url(token) if token.lower().startswith("http") else ""
    # A ClickUp attachment id is `<uuid>.<ext>` and its download link carries
    # the same uuid, so either spelling finds the row by prefix.
    prefix = links.uuid_prefix(token)
    if prefix is None and normalized:
        prefix = links.clickup_file_uuid(normalized)

    return _references(
        f"find reference {token[:40]}",
        FIND_SQL,
        {
            "token": token,
            "url": normalized or token,
            "prefix": f"{prefix}%" if prefix else "",
        },
        url,
    )


def known_task(task_id: str, *, url: str | None = None) -> TaskFacts | None:
    """What the table knows about a task, if it has ever carried a reference."""

    def run() -> TaskFacts | None:
        with psycopg.connect(url or dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                cur.execute(TASK_SQL, {"task_id": task_id})
                row = cur.fetchone()
                return TaskFacts(**row) if row else None

    return _run(f"known task {task_id}", run)


def task_ids_known(*, url: str | None = None, origin: str = "clickup") -> list[str]:
    """Every task (or, for Notion, page) of one connector the table has seen."""

    def run() -> list[str]:
        with psycopg.connect(url or dsn()) as conn, conn.cursor() as cur:
            cur.execute(KNOWN_TASKS_SQL, {"origin": origin})
            return [row[0] for row in cur.fetchall()]

    return _run("known tasks", run)


def mark_opened(reference_id: str, status: str, *, url: str | None = None) -> None:
    """Record that a reference was opened on request, and how it went.

    Never raises: a bookkeeping failure must not cost the person their answer.
    """

    def run() -> None:
        with psycopg.connect(url or dsn()) as conn, conn.cursor() as cur:
            cur.execute(MARK_OPENED_SQL, {"reference_id": reference_id, "status": status[:200]})
            conn.commit()

    try:
        _run(f"mark opened {reference_id}", run)
    except Exception as err:
        log.info("could not record the open of %s: %s", reference_id, err)



DELETE_TASK_SQL = """
DELETE FROM task_attachments
 WHERE task_id = %(task_id)s
   AND found_in <> 'workspace'
RETURNING title
"""

# A row marked removed is kept so the history survives a re-upload and so
# "what did this task carry in August" stays answerable. Kept is not the same
# as kept forever, and nothing had ever decided the second part.
FORGET_REMOVED_SQL = """
DELETE FROM task_attachments
 WHERE removed_at IS NOT NULL
   AND removed_at < %(cutoff)s
   AND origin = %(origin)s
RETURNING title
"""


def forget_removed_before(cutoff, *, url: str | None = None, origin: str = "clickup") -> list[str]:
    """Drop one connector's rows marked removed before `cutoff`. Returns their titles.

    Only rows that were already marked: a live reference is never touched by
    age, because how long a file has been on a task says nothing about whether
    it should stay. The cutoff is what makes this a retention rule rather than
    a purge, so a file removed on Monday is still on record on Saturday.
    """
    return _delete_returning_titles(
        "forget removed references", FORGET_REMOVED_SQL, {"cutoff": cutoff, "origin": origin}, url
    )


def delete_task_references(task_id: str, *, url: str | None = None) -> list[str]:
    """Delete every reference on one task. Returns the titles that went.

    For the cleanup only, and the one place here that deletes rather than
    marks. Marking is for a file a live task stopped carrying: the row is then
    the record that the link existed, and an answer can say it was removed on
    the 3rd. A task ClickUp no longer has is a different thing. Nothing will
    ever ask about it again, the rows can only surface as references to work
    that does not exist, and leaving them is hoarding rather than history.
    """
    return _delete_returning_titles(
        f"delete every reference on {task_id}", DELETE_TASK_SQL, {"task_id": task_id}, url
    )
