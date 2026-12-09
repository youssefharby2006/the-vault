"""Remove what Notion no longer has, slowly and visibly (FR-25).

The poll cannot do this. It only sees pages the search returns, and a deleted
page is never returned again, so its documents, its discussion and its
references sit in the index forever. This sweep is the other half: it walks
what the index believes it holds and asks Notion whether each page is still
there. The rule, the evidence and the ceiling are clickup/cleanup.py's, for
the same failure.

What counts as a confirmed miss is the whole question, and only Notion
positively saying `object_not_found` does (client.PageGone). A 401 or 403
means the token lost access; a 5xx, a timeout or a dead connection is an
outage. Those leave the counter alone. A page that answers is alive, and its
counters reset. Notion also answers `object_not_found` for a page the
integration was simply un-shared from, which is why removal waits for three
confirmed misses across 72 hours rather than acting on one.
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
from ingestion_pipeline import deletion, inventory
from ingestion_pipeline.load_rows import delete_rows
from ingestion_pipeline.locks import DocumentBusy
from notion import config
from notion.client import NotionClient, NotionStopped, PageGone, _is_gone
from notion.maintenance import maintenance_lock

log = logging.getLogger(__name__)


@dataclass
class CleanupReport:
    """What one sweep did, in the shape the poll report uses."""

    pages_checked: int = 0
    alive: int = 0
    missing: int = 0
    failed: int = 0
    pages_removed: int = 0
    documents_removed: int = 0
    chunks_removed: int = 0
    comment_threads_removed: int = 0
    references_removed: int = 0
    references_forgotten: int = 0
    stopped: bool = False
    deferred: bool = False
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [
            f"{self.pages_checked} page(s) checked: {self.alive} alive, "
            f"{self.missing} missing, {self.failed} could not be checked",
            f"removed {self.pages_removed} page(s): {self.documents_removed} document(s) "
            f"({self.chunks_removed} chunk(s)), {self.comment_threads_removed} discussion(s), "
            f"{self.references_removed} reference(s)",
        ]
        if self.references_forgotten:
            parts.append(
                f"forgot {self.references_forgotten} reference(s) removed over "
                f"{config.FORGET_REMOVED_AFTER_DAYS} days ago"
            )
        if self.stopped:
            parts.append("stopped for shutdown")
        if self.deferred:
            parts.append("deferred: Notion maintenance already running")
        if self.errors:
            parts.append(f"{len(self.errors)} error(s)")
        return "; ".join(parts)


@dataclass(frozen=True)
class KnownPage:
    page_id: str
    # Only references, nothing in the inventory: its counters live on the
    # reference rows instead.
    reference_only: bool = False


KNOWN_PAGES_SQL = """
SELECT DISTINCT metadata->>'notion_page_id' AS page_id
  FROM ingested_documents
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'notion_page_id' IS NOT NULL
 ORDER BY 1
"""

RECORD_MISS_SQL = """
UPDATE ingested_documents
   SET last_checked = now(),
       consecutive_missing = consecutive_missing + 1,
       first_missing_at = COALESCE(first_missing_at, now()),
       status = 'missing'
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'notion_page_id' = %(page_id)s
RETURNING consecutive_missing, first_missing_at
"""

CLEAR_MISS_SQL = """
UPDATE ingested_documents
   SET last_checked = now(),
       consecutive_missing = 0,
       first_missing_at = NULL,
       status = CASE WHEN status = 'missing' THEN 'active' ELSE status END
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'notion_page_id' = %(page_id)s
   AND (consecutive_missing > 0 OR first_missing_at IS NOT NULL OR status = 'missing')
"""

FORGET_SQL = """
DELETE FROM ingested_documents
 WHERE collection = ANY(%(collections)s)
   AND metadata->>'notion_page_id' = %(page_id)s
"""

# A page with live references and nothing in the inventory: one that left a
# finished status (which empties its index) and was then deleted. Only this
# connector's rows: the table is shared with ClickUp, whose task ids are
# checked by its own sweep.
REFERENCE_ONLY_PAGES_SQL = """
SELECT DISTINCT task_id AS page_id
  FROM task_attachments
 WHERE removed_at IS NULL
   AND origin = %(origin)s
   AND task_id NOT IN (
       SELECT metadata->>'notion_page_id'
         FROM ingested_documents
        WHERE collection = ANY(%(collections)s)
          AND metadata->>'notion_page_id' IS NOT NULL
   )
 ORDER BY 1
"""

REFERENCE_RECORD_MISS_SQL = """
UPDATE task_attachments
   SET consecutive_missing = consecutive_missing + 1,
       first_missing_at = COALESCE(first_missing_at, now())
 WHERE task_id = %(page_id)s
   AND origin = %(origin)s
   AND removed_at IS NULL
RETURNING consecutive_missing, first_missing_at
"""

REFERENCE_CLEAR_MISS_SQL = """
UPDATE task_attachments
   SET consecutive_missing = 0,
       first_missing_at = NULL
 WHERE task_id = %(page_id)s
   AND origin = %(origin)s
   AND (consecutive_missing > 0 OR first_missing_at IS NOT NULL)
"""


def collections() -> list[str]:
    return [config.COLLECTION, config.COMMENT_COLLECTION]


def _params(page_id: str = "") -> dict:
    return {"collections": collections(), "origin": config.ORIGIN, "page_id": page_id}


def known_pages(*, url: str | None = None) -> list[KnownPage]:
    """Every page the index holds something for, references alone included."""
    with psycopg.connect(url or inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(KNOWN_PAGES_SQL, _params())
            indexed = cur.fetchall()
            cur.execute(REFERENCE_ONLY_PAGES_SQL, _params())
            reference_only = cur.fetchall()
    return [
        KnownPage(page_id=row["page_id"], reference_only=only)
        for rows, only in ((indexed, False), (reference_only, True))
        for row in rows
        if row["page_id"]
    ]


def is_confirmed_missing(err: BaseException) -> bool:
    """Only Notion saying the object does not exist. Everything else is an
    outage or an access problem, and never evidence of deletion."""
    while err is not None:
        if isinstance(err, PageGone):
            return True
        if isinstance(err, httpx.HTTPStatusError):
            return _is_gone(err.response)
        err = err.__cause__ or err.__context__
    return False


def sweep(
    client: NotionClient | None = None,
    *,
    url: str | None = None,
    stop: threading.Event | None = None,
) -> CleanupReport:
    """One pass, then the housekeeping that is not conditional on it."""
    if not config.CLEANUP_ENABLED:
        log.info("notion cleanup is off (NOTION_CLEANUP_ENABLED)")
        return CleanupReport()

    try:
        with maintenance_lock():
            report = _sweep(client, url=url, stop=stop)
            if not report.stopped:
                _forget_old_references(report, url=url)
            return report
    except DocumentBusy:
        log.info("Notion maintenance already running; cleanup deferred")
        return CleanupReport(deferred=True)


def _sweep(client, *, url: str | None, stop: threading.Event | None) -> CleanupReport:
    report = CleanupReport()
    owned = client is None
    if owned:
        client = NotionClient(stop=stop)
    try:
        return _check_every_page(client, report, url=url, stop=stop)
    finally:
        if owned:
            client.close()


def _check_every_page(client, report: CleanupReport, *, url: str | None, stop) -> CleanupReport:
    pages = known_pages(url=url)
    report.pages_checked = len(pages)
    if not pages:
        return report

    ready: list[tuple[KnownPage, int, datetime | None]] = []

    for page in pages:
        if stop is not None and stop.is_set():
            report.stopped = True
            return report
        try:
            current = client.get_page(page.page_id)
            if current.archived:
                raise PageGone(f"pages/{page.page_id}: archived or in_trash")
        except NotionStopped:
            report.stopped = True
            return report
        except Exception as err:  # noqa: BLE001 - the client raises several types
            if not is_confirmed_missing(err):
                report.failed += 1
                log.info("could not check %s, leaving its counters alone: %s", page.page_id, str(err)[:120])
                continue
            report.missing += 1
            misses, first_missing = _record_miss(page, url=url)
            if _ready_to_remove(misses, first_missing):
                ready.append((page, misses, first_missing))
            else:
                log.info(
                    "%s is missing (%d of %d confirmed, first seen missing %s)",
                    page.page_id, misses, config.MISSING_RUNS_BEFORE_DELETE,
                    first_missing.isoformat() if first_missing else "just now",
                )
            continue

        report.alive += 1
        _clear_miss(page, url=url)

    if not ready:
        return report

    # The ClickUp sweep's rule, shared rather than restated: this copy used a
    # bare ratio, so with 19 known pages and a 5% ceiling one page out was
    # 5.3% and was refused, and a small index could never remove anything.
    message = deletion.refusal(
        ready=len(ready),
        known=len(pages),
        ceiling=config.MAX_DELETE_FRACTION,
        noun="page",
        setting="NOTION_MAX_DELETE_FRACTION",
    )
    if message:
        log.error(message)
        report.errors.append(message)
        return report

    for page, misses, first_missing in ready:
        _remove(page, misses, first_missing, report, url=url)
    return report


def _forget_old_references(report: CleanupReport, *, url: str | None = None) -> None:
    days = config.FORGET_REMOVED_AFTER_DAYS
    if not days:
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        forgotten = reference_store.forget_removed_before(cutoff, url=url, origin=config.ORIGIN)
    except Exception as err:
        message = f"could not forget old references: {err}"
        log.warning(message)
        report.errors.append(message)
        return
    report.references_forgotten = len(forgotten)
    if forgotten:
        log.info("forgot %d reference(s) removed before %s", len(forgotten), cutoff.date())


def _record_miss(page: KnownPage, *, url: str | None = None) -> tuple[int, datetime | None]:
    sql = REFERENCE_RECORD_MISS_SQL if page.reference_only else RECORD_MISS_SQL
    with psycopg.connect(url or inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(sql, _params(page.page_id))
            rows = cur.fetchall()
            conn.commit()
    if not rows:
        return 0, None
    misses = max(int(row["consecutive_missing"] or 0) for row in rows)
    stamps = [row["first_missing_at"] for row in rows if row["first_missing_at"]]
    return misses, min(stamps) if stamps else None


def _clear_miss(page: KnownPage, *, url: str | None = None) -> None:
    sql = REFERENCE_CLEAR_MISS_SQL if page.reference_only else CLEAR_MISS_SQL
    with psycopg.connect(url or inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(sql, _params(page.page_id))
        conn.commit()


def _ready_to_remove(misses: int, first_missing: datetime | None) -> bool:
    """Both conditions, never either (FR-25)."""
    if misses < config.MISSING_RUNS_BEFORE_DELETE:
        return False
    hours = config.MISSING_HOURS_BEFORE_DELETE
    if not hours:
        return True
    if first_missing is None:
        return False
    stamp = first_missing if first_missing.tzinfo else first_missing.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp >= timedelta(hours=hours)


def _remove(page: KnownPage, misses: int, first_missing, report: CleanupReport, *, url: str | None = None) -> None:
    """Take one confirmed-gone page out, and write down what went."""
    documents = inventory.documents_by_metadata(config.COLLECTION, "notion_page_id", page.page_id, url=url)
    threads = inventory.documents_by_metadata(config.COMMENT_COLLECTION, "notion_page_id", page.page_id, url=url)
    dsn = url or inventory.dsn()
    chunks = 0
    paths: list[str] = []

    try:
        for state in documents:
            chunks += delete_rows(
                dsn, table=config.DOCUMENT_TABLE, collection=config.COLLECTION,
                source_path=state.source_path, source_pipeline=config.ORIGIN,
            )
            paths.append(state.source_path)
        for state in threads:
            delete_rows(dsn, table=config.COMMENT_TABLE, collection=config.COMMENT_COLLECTION, source_path=state.source_path)
        references = reference_store.delete_task_references(page.page_id, url=url)
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(FORGET_SQL, _params(page.page_id))
            conn.commit()
    except Exception as err:  # noqa: BLE001 - one bad page must not stop the sweep
        message = f"could not remove {page.page_id}: {err}"
        log.warning(message)
        report.errors.append(message)
        return

    report.pages_removed += 1
    report.documents_removed += len(documents)
    report.chunks_removed += chunks
    report.comment_threads_removed += len(threads)
    report.references_removed += len(references)
    # Identifiers, not titles (FR-30).
    log.info(
        "removed %s: %d document(s) (%d chunk(s)), %d discussion(s), %d reference(s); "
        "missing since %s, %d consecutive miss(es). Documents: %s",
        page.page_id, len(documents), chunks, len(threads), len(references),
        first_missing.isoformat() if first_missing else "unknown", misses, ", ".join(paths) or "none",
    )
