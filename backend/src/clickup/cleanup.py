"""Remove what ClickUp no longer has, slowly and visibly (FR-25).

The poll cannot do this. It only sees tasks the listing returns, and a deleted
task is never listed again, so its documents, its comment thread and its
references sit in the index forever, retrievable and citable for work nobody
can open. This sweep is the other half: it walks what the index believes it
holds and asks ClickUp whether each task is still there.

The rule is the corpus sweep's, deliberately, because the failure it guards
against is the same one. A task is removed only after three consecutive
confirmed misses spanning at least 72 hours. Both conditions, never either:
three misses inside one afternoon is evidence that one afternoon went badly.

What counts as a confirmed miss is the whole question, and only a 404 does. A
401 or 403 means the token lost access, which happens when somebody moves a
task between workspaces and says nothing about whether it exists. A 5xx, a
timeout or a dead connection is an outage. Those are recorded as failures and
the counter is left alone, so an afternoon of ClickUp trouble cannot empty
anything. A task that answers is alive, and its counters reset.

A confirmed-gone task is removed outright: its chunks, its comment thread, its
references and its inventory rows. Nothing is kept back. Marking a row is how
this codebase records a file a *live* task stopped carrying, so an answer can
say it was removed on the 3rd; a task ClickUp no longer has is a different
thing, and rows about it can only ever surface as references to work that does
not exist. The removal is announced in the log and counted in the report, which
is where every other thing the poll does is announced.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import psycopg.rows

from attachments import store as reference_store
from clickup import config
from clickup.client import ClickUpClient, ClickUpStopped
from clickup.source import build_client
from ingestion_pipeline import deletion, inventory
from ingestion_pipeline.load_comments import delete_comments
from ingestion_pipeline.load_rows import delete_rows

log = logging.getLogger(__name__)


@dataclass
class CleanupReport:
    """What one sweep did, in the shape the poll report uses."""

    tasks_checked: int = 0
    alive: int = 0
    missing: int = 0
    failed: int = 0
    tasks_removed: int = 0
    documents_removed: int = 0
    chunks_removed: int = 0
    comment_threads_removed: int = 0
    references_removed: int = 0
    references_forgotten: int = 0
    # Ended early for a shutdown. Nothing was removed, and the day is not
    # marked swept, so the next process runs it again.
    stopped: bool = False
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [
            f"{self.tasks_checked} task(s) checked: {self.alive} alive, "
            f"{self.missing} missing, {self.failed} could not be checked",
            f"removed {self.tasks_removed} task(s): {self.documents_removed} document(s) "
            f"({self.chunks_removed} chunk(s)), {self.comment_threads_removed} comment "
            f"thread(s), {self.references_removed} reference(s)",
        ]
        if self.references_forgotten:
            parts.append(
                f"forgot {self.references_forgotten} reference(s) removed over "
                f"{config.FORGET_REMOVED_AFTER_DAYS} days ago"
            )
        if self.stopped:
            parts.append("stopped for shutdown")
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return "; ".join(parts)


@dataclass(frozen=True)
class KnownTask:
    """A task the index holds something for."""

    task_id: str
    task_name: str
    list_name: str
    # Only references, nothing in the inventory: its counters live on the
    # reference rows instead.
    reference_only: bool = False


KNOWN_TASKS_SQL = """
SELECT metadata->>'clickup_task_id'                    AS task_id,
       max(metadata->>'clickup_task_name')             AS task_name,
       max(metadata->>'clickup_list_name')             AS list_name
  FROM ingested_documents
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'clickup_task_id' IS NOT NULL
 GROUP BY 1
 ORDER BY 1
"""

RECORD_MISS_SQL = """
UPDATE ingested_documents
   SET last_checked = now(),
       consecutive_missing = consecutive_missing + 1,
       first_missing_at = COALESCE(first_missing_at, now()),
       status = 'missing'
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'clickup_task_id' = %(task_id)s
RETURNING consecutive_missing, first_missing_at
"""

CLEAR_MISS_SQL = """
UPDATE ingested_documents
   SET last_checked = now(),
       consecutive_missing = 0,
       first_missing_at = NULL,
       status = CASE WHEN status = 'missing' THEN 'active' ELSE status END
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'clickup_task_id' = %(task_id)s
   AND (consecutive_missing > 0 OR first_missing_at IS NOT NULL OR status = 'missing')
"""

FORGET_SQL = """
DELETE FROM ingested_documents
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'clickup_task_id' = %(task_id)s
"""

# A task with live references and nothing in the inventory. Reopening a task
# empties its index but keeps the files it still carries, so one reopened and
# then deleted was never checked by anything: its references stayed live and
# `/attachment` kept offering files from a task that did not exist.
REFERENCE_ONLY_TASKS_SQL = """
SELECT task_id,
       max(task_name)             AS task_name,
       max(list_name)             AS list_name
  FROM task_attachments
 WHERE removed_at IS NULL
   -- Workspace Doc rows belong to the Doc listing, which counts their misses
   -- itself. One with no task would be checked as task '' and 404, and three
   -- of those would delete every Doc row at once.
   AND found_in <> 'workspace'
   -- Only this connector's rows: the Notion connector shares the table, and
   -- its page ids would 404 here every time.
   AND origin = 'clickup'
   AND task_id NOT IN (
       SELECT metadata->>'clickup_task_id'
         FROM ingested_documents
        WHERE collection = ANY(%(collections)s)
          AND metadata->>'clickup_task_id' IS NOT NULL
   )
 GROUP BY task_id
 ORDER BY task_id
"""

REFERENCE_RECORD_MISS_SQL = """
UPDATE task_attachments
   SET consecutive_missing = consecutive_missing + 1,
       first_missing_at = COALESCE(first_missing_at, now())
 WHERE task_id = %(task_id)s
   AND removed_at IS NULL
   AND found_in <> 'workspace'
RETURNING consecutive_missing, first_missing_at
"""

REFERENCE_CLEAR_MISS_SQL = """
UPDATE task_attachments
   SET consecutive_missing = 0,
       first_missing_at = NULL
 WHERE task_id = %(task_id)s
   AND (consecutive_missing > 0 OR first_missing_at IS NOT NULL)
   AND found_in <> 'workspace'
"""


def collections() -> list[str]:
    return [config.COLLECTION, config.COMMENT_COLLECTION]


def known_tasks(*, url: str | None = None) -> list[KnownTask]:
    """Every task the index holds something for, references alone included."""
    params = {"collections": collections()}
    with psycopg.connect(url or inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(KNOWN_TASKS_SQL, params)
            indexed = cur.fetchall()
            cur.execute(REFERENCE_ONLY_TASKS_SQL, params)
            reference_only = cur.fetchall()
    return [
        KnownTask(
            task_id=row["task_id"],
            task_name=row["task_name"] or "",
            list_name=row["list_name"] or "",
            reference_only=only,
        )
        for rows, only in ((indexed, False), (reference_only, True))
        for row in rows
        if row["task_id"]
    ]


def is_confirmed_missing(err: BaseException) -> bool:
    """Only a 404. Everything else is an outage or an access problem.

    The distinction is the whole safety of this sweep: a 401 after somebody
    moves a task between workspaces, or a 503 during a bad afternoon, must
    never be counted as evidence that work was deleted.
    """
    while err is not None:
        if isinstance(err, httpx.HTTPStatusError):
            return err.response.status_code == 404
        err = err.__cause__ or err.__context__
    return False


def sweep(
    client: ClickUpClient | None = None,
    *,
    url: str | None = None,
    stop: threading.Event | None = None,
) -> CleanupReport:
    """One pass, then the housekeeping that is not conditional on it.

    Split so the retention purge runs whatever the pass decided: a sweep where
    every task was alive still has rows to forget, and an early return for a
    ceiling, an empty workspace or an error must not skip them.

    CLICKUP_CLEANUP_ENABLED=0 turns both off, whichever way the sweep starts:
    the schedule already checked it, and `--cleanup` did not, so the switch
    that means nothing is removed still let references be forgotten. A sweep
    stopped for a shutdown forgets nothing either; the next process runs both.
    """
    if not config.CLEANUP_ENABLED:
        log.info("clickup cleanup is off (CLICKUP_CLEANUP_ENABLED)")
        return CleanupReport()

    report = CleanupReport()
    try:
        report = _sweep(client, url=url, stop=stop)
    finally:
        if not report.stopped:
            _forget_old_references(report, url=url)
    return report


def _sweep(
    client: ClickUpClient | None = None,
    *,
    url: str | None = None,
    stop: threading.Event | None = None,
) -> CleanupReport:
    """Check every task the index holds, and remove what is confirmed gone."""
    report = CleanupReport()
    if not config.CLEANUP_ENABLED:
        log.info("clickup cleanup is off (CLICKUP_CLEANUP_ENABLED)")
        return report

    # Closed here only when made here: a caller's client is the caller's.
    owned = client is None
    if owned:
        # `clickup.source`, never `ClickUpClient` directly: under the gateway
        # (the deployed default) a direct client 401s on every task, which is
        # counted as an outage, so nothing is ever confirmed gone.
        client = build_client(stop=stop)
    try:
        return _check_every_task(client, report, url=url, stop=stop)
    finally:
        if owned:
            client.close()


def _check_every_task(
    client: ClickUpClient,
    report: CleanupReport,
    *,
    url: str | None,
    stop: threading.Event | None,
) -> CleanupReport:
    tasks = known_tasks(url=url)
    report.tasks_checked = len(tasks)
    if not tasks:
        return report

    ready: list[tuple[KnownTask, int, datetime | None]] = []

    for task in tasks:
        # A stopped pass returns before the ceiling and before anything is
        # removed, so a partial picture never deletes.
        if stop is not None and stop.is_set():
            report.stopped = True
            return report
        try:
            client.get_task(task.task_id)
        except ClickUpStopped:
            report.stopped = True
            return report
        except Exception as err:  # noqa: BLE001 - the client raises several types
            if not is_confirmed_missing(err):
                report.failed += 1
                log.info(
                    "could not check %s, leaving its counters alone: %s",
                    task.task_id,
                    str(err)[:120],
                )
                continue

            report.missing += 1
            misses, first_missing = _record_miss(
                task.task_id, url=url, reference_only=task.reference_only
            )
            if _ready_to_remove(misses, first_missing):
                ready.append((task, misses, first_missing))
            else:
                log.info(
                    "%s is missing (%d of %d confirmed, first seen missing %s)",
                    task.task_id,
                    misses,
                    config.MISSING_RUNS_BEFORE_DELETE,
                    first_missing.isoformat() if first_missing else "just now",
                )
            continue

        report.alive += 1
        _clear_miss(task.task_id, url=url, reference_only=task.reference_only)

    if not ready:
        return report

    # A source that 404s for everything after a bad deploy must not be able to
    # empty the index. Stop and be seen, rather than proceed carefully. The
    # rule is shared with the Notion sweep (ingestion_pipeline.deletion).
    message = deletion.refusal(
        ready=len(ready),
        known=len(tasks),
        ceiling=config.MAX_DELETE_FRACTION,
        noun="task",
        setting="CLICKUP_MAX_DELETE_FRACTION",
    )
    if message:
        log.error(message)
        report.errors.append(message)
        return report

    for task, misses, first_missing in ready:
        _remove(task, misses, first_missing, report, url=url)

    return report


def _forget_old_references(report: CleanupReport, *, url: str | None = None) -> None:
    """Drop rows that have been marked removed for longer than the retention.

    Last, and never conditional on the rest of the sweep: this is housekeeping
    on rows whose task may be perfectly healthy, and it should still happen on
    a sweep where every task was alive.
    """
    days = config.FORGET_REMOVED_AFTER_DAYS
    if not days:
        return

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        forgotten = reference_store.forget_removed_before(cutoff, url=url, origin="clickup")
    except Exception as err:
        message = f"could not forget old references: {err}"
        log.warning(message)
        report.errors.append(message)
        return

    report.references_forgotten = len(forgotten)
    if forgotten:
        # Counted, not named: a reference's title is routinely the client's
        # name (FR-30, ADR-003).
        log.info("forgot %d reference(s) removed before %s", len(forgotten), cutoff.date())


def _record_miss(
    task_id: str, *, url: str | None = None, reference_only: bool = False
) -> tuple[int, datetime | None]:
    """Count one confirmed miss across every row the task has.

    Its inventory rows, or its live references when it has nothing else.
    `first_missing_at` is stamped once and left, because the 72-hour rule
    measures from when the task vanished, not from when we last noticed.
    """
    sql = REFERENCE_RECORD_MISS_SQL if reference_only else RECORD_MISS_SQL
    with psycopg.connect(url or inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(sql, {"collections": collections(), "task_id": task_id})
            rows = cur.fetchall()
            conn.commit()
    if not rows:
        return 0, None
    misses = max(int(row["consecutive_missing"] or 0) for row in rows)
    stamps = [row["first_missing_at"] for row in rows if row["first_missing_at"]]
    return misses, min(stamps) if stamps else None


def _clear_miss(task_id: str, *, url: str | None = None, reference_only: bool = False) -> None:
    """The task answered, so whatever it was, it is not gone."""
    sql = REFERENCE_CLEAR_MISS_SQL if reference_only else CLEAR_MISS_SQL
    with psycopg.connect(url or inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(sql, {"collections": collections(), "task_id": task_id})
        conn.commit()


def _ready_to_remove(misses: int, first_missing: datetime | None) -> bool:
    """Both conditions, never either (FR-25). The ClickUp Doc listing uses it too."""
    if misses < config.MISSING_RUNS_BEFORE_DELETE:
        return False
    hours = config.MISSING_HOURS_BEFORE_DELETE
    if not hours:
        return True
    if first_missing is None:
        return False
    stamp = first_missing
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp >= timedelta(hours=hours)


def _remove(
    task: KnownTask,
    misses: int,
    first_missing: datetime | None,
    report: CleanupReport,
    *,
    url: str | None = None,
) -> None:
    """Take one confirmed-gone task out, and write down what went."""
    documents = inventory.documents_by_metadata(
        config.COLLECTION, "clickup_task_id", task.task_id, url=url
    )
    comments = inventory.documents_by_metadata(
        config.COMMENT_COLLECTION, "clickup_task_id", task.task_id, url=url
    )

    dsn = url or inventory.dsn()
    chunks = 0
    paths: list[str] = []

    try:
        for state in documents:
            chunks += delete_rows(
                dsn,
                table=config.DOCUMENT_TABLE,
                source_pipeline=config.ORIGIN,
                collection=config.COLLECTION,
                source_path=state.source_path,
            )
            paths.append(state.source_path)

        for state in comments:
            delete_comments(dsn, config.COMMENT_COLLECTION, state.source_path)

        references = reference_store.delete_task_references(task.task_id, url=url)

        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(FORGET_SQL, {"collections": collections(), "task_id": task.task_id})
            conn.commit()
    except Exception as err:  # noqa: BLE001 - one bad task must not stop the sweep
        message = f"could not remove {task.task_id}: {err}"
        log.warning(message)
        report.errors.append(message)
        return

    report.tasks_removed += 1
    report.documents_removed += len(documents)
    report.chunks_removed += chunks
    report.comment_threads_removed += len(comments)
    report.references_removed += len(references)

    # Identifiers, not names (FR-30, ADR-003). A task's name and its list are
    # routinely the client's, and a title is often a file name. Each source
    # path is the task's link plus an attachment or file id, which is enough
    # to answer a consultant who asks what happened to one they cited.
    log.info(
        "removed %s: %d document(s) (%d chunk(s)), %d comment thread(s), "
        "%d reference(s); missing since %s, %d consecutive miss(es). Documents: %s",
        task.task_id,
        len(documents),
        chunks,
        len(comments),
        len(references),
        first_missing.isoformat() if first_missing else "unknown",
        misses,
        ", ".join(paths) or "none",
    )
