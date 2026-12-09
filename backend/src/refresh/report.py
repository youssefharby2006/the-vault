"""Did the weekend pass go well?

`--status` answers "what does the inventory hold". This answers the question
somebody actually has on a Sunday, which is different: a pass ran, or did not,
and something either needs attention or does not.

Read-only, and safe to run at any time. It reads the inventory, cross-checks it
against the chunks, and reads back the pass summaries the sweep itself logged.

The checks are chosen so that each one fails loudly for a different real
failure, rather than being counts for their own sake:

  nothing checked        the scheduler never ran, or the window never opened
  stopped early          the pass ran out of window with work left
  documents failing      the source is refusing us, or an extractor broke
  chunk mismatch         a re-index half-committed, which must never happen
  orphan chunks          rows nothing can cite a source for
  sitemap coverage       the short-circuit is dormant until this reaches 100%,
                         and on the second weekend onward it is what makes a
                         pass cost tens of requests rather than thousands
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import psycopg
import psycopg.rows

from ingestion_pipeline import inventory
from logging_config import log_directory
from refresh import config

# Friday plus Saturday plus Sunday morning, so a report run any time on Sunday
# still describes the weekend that just happened.
DEFAULT_WINDOW_HOURS = 72

_PASS_LINE = re.compile(r"refresh finished (?P<body>.+)$")


@dataclass
class CollectionReport:
    collection: str
    documents: int = 0
    checked_in_window: int = 0
    reindexed_in_window: int = 0
    # Kept apart from the line above, because a document indexed for the first
    # time is an addition and not a re-index, and lumping them together makes a
    # collection the fallback has only just filled look like one the sweep is
    # re-embedding wholesale every pass.
    first_seen_in_window: int = 0
    failing: int = 0
    missing: int = 0
    soft_deleted: int = 0
    unprimed: int = 0
    with_sitemap_lastmod: int = 0
    chunk_mismatches: int = 0
    orphan_chunks: int = 0
    last_checked: datetime | None = None
    last_indexed: datetime | None = None
    concerns: list[str] = field(default_factory=list)

    @property
    def healthy(self) -> bool:
        return not self.concerns


def _fetch(collection: str, window_hours: int) -> CollectionReport:
    since = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    report = CollectionReport(collection=collection)

    with psycopg.connect(inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                """
                SELECT count(*)                                              AS documents,
                       count(*) FILTER (WHERE last_checked >= %(since)s)     AS checked_in_window,
                       count(*) FILTER (WHERE last_indexed >= %(since)s
                                          AND first_seen < %(since)s)        AS reindexed_in_window,
                       count(*) FILTER (WHERE first_seen >= %(since)s)       AS first_seen_in_window,
                       count(*) FILTER (WHERE consecutive_failures > 0)      AS failing,
                       count(*) FILTER (WHERE consecutive_missing > 0)       AS missing,
                       count(*) FILTER (WHERE content_hash = '')             AS unprimed,
                       count(*) FILTER (WHERE sitemap_lastmod <> '')         AS with_sitemap_lastmod,
                       max(last_checked)                                     AS last_checked,
                       max(last_indexed)                                     AS last_indexed
                  FROM ingested_documents
                 WHERE collection = %(collection)s
                   AND status <> 'soft_deleted'
                """,
                {"collection": collection, "since": since},
            )
            for key, value in dict(cur.fetchone() or {}).items():
                setattr(report, key, value)

            # Its own query, because every count above is deliberately over
            # active documents only and this one is the opposite. Counted
            # inside that query it was a FILTER on a status the WHERE clause
            # had already excluded, so the report said nothing had ever been
            # deleted no matter how many rows were soft-deleted.
            cur.execute(
                """
                SELECT count(*) AS soft_deleted
                  FROM ingested_documents
                 WHERE collection = %(collection)s
                   AND status = 'soft_deleted'
                """,
                {"collection": collection},
            )
            report.soft_deleted = (cur.fetchone() or {}).get("soft_deleted", 0)

            # The inventory's chunk_count against what document_chunks actually
            # holds. A disagreement means a re-index committed one and not the
            # other, which is the failure `replace_file_into_db` exists to make
            # impossible, so it is worth checking rather than trusting.
            cur.execute(
                """
                WITH actual AS (
                    SELECT source_path, count(*) AS n
                      FROM document_chunks WHERE collection = %(collection)s
                     GROUP BY source_path
                )
                SELECT count(*) AS mismatches
                  FROM ingested_documents d
                  LEFT JOIN actual a ON a.source_path = d.source_path
                 WHERE d.collection = %(collection)s
                   AND d.status = 'active'
                   AND coalesce(a.n, 0) <> d.chunk_count
                """,
                {"collection": collection},
            )
            report.chunk_mismatches = (cur.fetchone() or {}).get("mismatches", 0)

            cur.execute(
                """
                SELECT count(*) AS orphans
                  FROM document_chunks c
                 WHERE c.collection = %(collection)s
                   AND NOT EXISTS (
                       SELECT 1 FROM ingested_documents i
                        WHERE i.collection = c.collection
                          AND i.source_path = c.source_path)
                """,
                {"collection": collection},
            )
            report.orphan_chunks = (cur.fetchone() or {}).get("orphans", 0)

    _judge(report, window_hours)
    return report


def _judge(report: CollectionReport, window_hours: int) -> None:
    """Turn the numbers into things worth saying out loud, or nothing at all."""
    if report.documents == 0:
        return

    if report.checked_in_window == 0:
        report.concerns.append(
            f"no document was checked in the last {window_hours}h: the sweep did "
            "not run. Check REFRESH_ENABLED and that the window opened."
        )
    elif report.checked_in_window < report.documents:
        behind = report.documents - report.checked_in_window
        report.concerns.append(
            f"{behind:,} document(s) were not reached this pass; they lead the "
            "next one. Expected if the window closed early."
        )

    if report.chunk_mismatches:
        report.concerns.append(
            f"{report.chunk_mismatches:,} document(s) disagree with their chunk "
            "count. A re-index committed partially, which should be impossible."
        )

    if report.orphan_chunks:
        report.concerns.append(
            f"{report.orphan_chunks:,} chunk(s) have no inventory row and can be "
            "retrieved with no source to cite."
        )

    if report.failing:
        report.concerns.append(
            f"{report.failing:,} document(s) are failing to refresh, on the fetch "
            "or on the re-index. Outages never delete, so this is safe, but it "
            "means they are going stale."
        )


def recent_passes(limit: int = 10) -> list[str]:
    """The sweep's own summary of each pass, newest last.

    Read from the log rather than recomputed, because it is the only place that
    records whether a pass stopped early and why.
    """
    path = log_directory() / "vault.log"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    found = [m.group("body") for line in lines if (m := _PASS_LINE.search(line))]
    return found[-limit:]


def render(window_hours: int = DEFAULT_WINDOW_HOURS) -> str:
    """The whole report, as something a person reads once and acts on."""
    out: list[str] = []
    out.append(f"Refresh report, covering the last {window_hours}h")
    out.append(f"Window: {config.describe_window()}")
    out.append("")

    reports = [_fetch(name, window_hours) for name in config.COLLECTIONS]

    for report in reports:
        out.append(f"  {report.collection}")
        if report.documents == 0:
            out.append("    (empty)")
            out.append("")
            continue

        coverage = (
            f"{report.with_sitemap_lastmod:,}/{report.documents:,}"
            f"  ({100 * report.with_sitemap_lastmod / report.documents:.0f}%)"
        )
        rows = [
            ("documents", f"{report.documents:,}"),
            ("checked this window", f"{report.checked_in_window:,}"),
            ("re-indexed this window", f"{report.reindexed_in_window:,}"),
            ("first indexed this window", f"{report.first_seen_in_window:,}"),
            ("failing to refresh", f"{report.failing:,}"),
            ("missing, not yet deleted", f"{report.missing:,}"),
            ("soft-deleted (all time)", f"{report.soft_deleted:,}"),
            ("without a content hash", f"{report.unprimed:,}"),
            ("sitemap short-circuit", coverage),
            ("chunk-count mismatches", f"{report.chunk_mismatches:,}"),
            ("orphan chunks", f"{report.orphan_chunks:,}"),
            ("last checked", str(report.last_checked or "never")),
            ("last re-indexed", str(report.last_indexed or "never")),
        ]
        for label, value in rows:
            out.append(f"    {label:<26} {value}")
        out.append("")

    passes = recent_passes()
    if passes:
        out.append("  What each pass reported")
        for line in passes:
            out.append(f"    {line}")
        out.append("")

    concerns = [(r.collection, c) for r in reports for c in r.concerns]
    if concerns:
        out.append("  Needs attention")
        for collection, concern in concerns:
            out.append(f"    {collection}: {concern}")
    else:
        out.append("  Nothing needs attention.")

    return "\n".join(out)
