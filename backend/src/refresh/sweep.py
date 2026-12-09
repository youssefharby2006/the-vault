"""Deciding which documents are stale, and putting the fresh ones in their place.

One pass over one collection. Per document:

    conditional GET
      304                      -> nothing to do, record the check
      404 or 410               -> count it; delete only once the policy is met
      5xx, timeout, empty body -> count it as an outage, never as a deletion
      200                      -> extract, hash, compare
           same hash           -> the headers lied, record and move on
           new hash            -> store, chunk, embed, replace atomically

Almost every stage is borrowed. `extract_main_content` and `store_markdown` come
from the ingestion pipeline, `chunk_file` and `embed_chunk_file` are the same
ones the ClickUp sync uses, and `replace_file_into_db` was written for exactly
this path and left unused until now. What is new here is the decision, the
counters and the safety rails.

Three rules from FR-22 to FR-25 that the code is shaped around:

  * **The hash decides, not the headers.** A fresh Last-Modified on identical
    text is common and must not cost a re-embed.
  * **An outage is never a deletion.** 5xx and timeouts increment a failure
    counter and change nothing else.
  * **Deletion is slow and bounded.** Three confirmed misses spanning 72 hours
    before one document goes, and a pass that would remove more than 5% of a
    collection removes nothing and says so.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import psycopg
import psycopg.rows

# The scraper that built the HubSpot half of the corpus.
from hubspot_scraper.extraction import extract as extract_knowledge_article
from hubspot_scraper.preprocess_markdown import preprocess_markdown
from ingestion_pipeline import inventory
from ingestion_pipeline.chunk import chunk_file
from ingestion_pipeline.document import ExternalDocument
from ingestion_pipeline.embed import EmbeddingStopped, embed_chunk_file
from ingestion_pipeline.load_embeddings import delete_source, replace_file_into_db
from ingestion_pipeline.locks import DocumentBusy, document_lock
# The external pipeline's own cleaning, imported rather than repeated. It is
# underscored because scrape.py did not expect another caller; the alternative
# is a second copy of the two lines that decide what an arbitrary web page's
# text is, and two copies is how a corpus ends up holding two shapes.
from ingestion_pipeline.scrape import _clean_markdown as clean_external_page
from ingestion_pipeline.store import store_markdown
from refresh import config
from refresh import discovery
from refresh.discovery import Listing, fetch_sitemap
from refresh.fetch import Outcome, conditional_get, content_digest

log = logging.getLogger(__name__)


@dataclass
class Report:
    """What one pass did. Everything the log line and the tests need."""

    collection: str
    checked: int = 0
    unchanged: int = 0
    reindexed: int = 0
    primed: int = 0
    missing: int = 0
    deleted: int = 0
    failed: int = 0
    skipped_locked: int = 0
    # Documents the sitemap already answered for, costing no request at all.
    skipped_by_lastmod: int = 0
    discovered: int = 0
    chunks_written: int = 0
    deletions_withheld: int = 0
    # Set when the pass stopped before working through its candidates. Never
    # silent: a pass that ran out of window is not a pass that found nothing.
    stopped_early: str = ""
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"{self.collection}: checked {self.checked}, unchanged {self.unchanged}, "
            f"reindexed {self.reindexed} ({self.chunks_written} chunks), "
            f"primed {self.primed}, missing {self.missing}, deleted {self.deleted}, "
            f"failed {self.failed}, new {self.discovered}"
            + (
                f" (of which {self.skipped_by_lastmod} answered by the sitemap)"
                if self.skipped_by_lastmod
                else ""
            )
            + (
                # Never omitted when nonzero: a pass blocked entirely by a
                # stale lock touches nothing and would otherwise report the
                # same all-zero line as a pass with nothing to do.
                f", skipped {self.skipped_locked} held by another run"
                if self.skipped_locked
                else ""
            )
            + (
                f", stopped early: {self.stopped_early}"
                if self.stopped_early
                else ""
            )
        )


@dataclass(frozen=True)
class Candidate:
    """One row of the inventory, as the sweep needs it."""

    collection: str
    source_path: str
    source_url: str
    content_hash: str
    etag: str
    last_modified: str
    consecutive_missing: int
    first_missing_at: datetime | None
    title: str
    origin: str
    sensitivity: str
    sitemap_lastmod: str


# --------------------------------------------------------------- reading work


def candidates(collection: str, *, limit: int) -> list[Candidate]:
    """Documents worth checking, least recently checked first.

    That ordering is what makes an interrupted pass resume rather than restart:
    whatever was checked on Friday sorts to the back on Saturday.
    """
    with psycopg.connect(inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                """
                SELECT collection, source_path, source_url, content_hash, etag,
                       last_modified, consecutive_missing, first_missing_at,
                       title, origin, sensitivity, sitemap_lastmod
                  FROM ingested_documents
                 WHERE collection = %(collection)s
                   AND status <> 'soft_deleted'
                   AND origin <> ALL(%(self_maintained)s)
                 ORDER BY last_checked NULLS FIRST, source_path
                 LIMIT %(limit)s
                """,
                {
                    "collection": collection,
                    "limit": limit,
                    # Documents whose own connector keeps them current. Asked of
                    # the row rather than the collection, because a collection
                    # can hold documents from more than one origin.
                    "self_maintained": list(config.SELF_MAINTAINED_ORIGINS),
                },
            )
            return [Candidate(**row) for row in cur.fetchall()]


def live_document_count(collection: str) -> int:
    """How many documents the collection holds, for the 5% deletion guard."""
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(*) FROM ingested_documents
             WHERE collection = %s AND status <> 'soft_deleted'
            """,
            (collection,),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0


# --------------------------------------------------------------- writing state


def _record_check(
    candidate: Candidate,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    content_hash: str | None = None,
    chunk_count: int | None = None,
    sitemap_lastmod: str | None = None,
    reset_missing: bool = True,
    reset_failures: bool = True,
    touch_indexed: bool = False,
) -> None:
    """Write what this check learned, without touching what it did not.

    COALESCE on every optional column so a 304, which carries no validators at
    all, cannot blank the ones that produced it.
    """
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingested_documents
               SET last_checked = now(),
                   etag = COALESCE(%(etag)s, etag),
                   last_modified = COALESCE(%(last_modified)s, last_modified),
                   content_hash = COALESCE(%(content_hash)s, content_hash),
                   chunk_count = COALESCE(%(chunk_count)s, chunk_count),
                   sitemap_lastmod = COALESCE(%(sitemap_lastmod)s, sitemap_lastmod),
                   last_indexed = CASE WHEN %(touch_indexed)s
                                       THEN now() ELSE last_indexed END,
                   consecutive_missing = CASE WHEN %(reset_missing)s
                                              THEN 0 ELSE consecutive_missing END,
                   first_missing_at = CASE WHEN %(reset_missing)s
                                           THEN NULL ELSE first_missing_at END,
                   consecutive_failures = CASE WHEN %(reset_failures)s
                                               THEN 0 ELSE consecutive_failures END,
                   status = CASE WHEN %(reset_missing)s AND status = 'missing'
                                 THEN 'active' ELSE status END
             WHERE collection = %(collection)s AND source_path = %(source_path)s
            """,
            {
                "collection": candidate.collection,
                "source_path": candidate.source_path,
                "etag": etag,
                "last_modified": last_modified,
                "content_hash": content_hash,
                "chunk_count": chunk_count,
                "sitemap_lastmod": sitemap_lastmod,
                "touch_indexed": touch_indexed,
                "reset_missing": reset_missing,
                "reset_failures": reset_failures,
            },
        )


def _record_failure(candidate: Candidate, detail: str) -> None:
    """An outage. Counted, and nothing else: never a step toward deletion."""
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingested_documents
               SET last_checked = now(),
                   consecutive_failures = consecutive_failures + 1,
                   metadata = metadata || jsonb_build_object('last_error', %(detail)s::text)
             WHERE collection = %(collection)s AND source_path = %(source_path)s
            """,
            {
                "collection": candidate.collection,
                "source_path": candidate.source_path,
                "detail": detail[:200],
            },
        )


def _record_missing(candidate: Candidate) -> int:
    """Count one confirmed miss. Returns the new count.

    `first_missing_at` is stamped only on the first one, because the 72-hour
    rule measures from when the page first vanished, not from the most recent
    time we noticed.
    """
    with psycopg.connect(inventory.dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                """
                UPDATE ingested_documents
                   SET last_checked = now(),
                       consecutive_missing = consecutive_missing + 1,
                       first_missing_at = COALESCE(first_missing_at, now()),
                       status = 'missing'
                 WHERE collection = %(collection)s AND source_path = %(source_path)s
                 RETURNING consecutive_missing, first_missing_at
                """,
                {
                    "collection": candidate.collection,
                    "source_path": candidate.source_path,
                },
            )
            row = cur.fetchone()
            return int(row["consecutive_missing"]) if row else 0


def _soft_delete(candidate: Candidate) -> None:
    """Remove the chunks, keep the row.

    The row stays so the document does not simply reappear on the next sweep as
    something new, and so an operator can see what was removed and when.
    """
    delete_source(inventory.dsn(), candidate.collection, candidate.source_path)
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingested_documents
               SET status = 'soft_deleted', chunk_count = 0, last_checked = now()
             WHERE collection = %s AND source_path = %s
            """,
            (candidate.collection, candidate.source_path),
        )


def _ready_to_delete(candidate: Candidate, misses: int) -> bool:
    """Both conditions, never either (FR-25).

    Three misses inside one afternoon is not evidence a page is gone. Three
    misses spanning three days is.
    """
    if misses < config.MISSING_RUNS_BEFORE_DELETE:
        return False

    started = candidate.first_missing_at
    if started is None:
        return False

    age = datetime.now(timezone.utc) - started
    return age >= timedelta(hours=config.MISSING_HOURS_BEFORE_DELETE)


# ------------------------------------------------------------- one document


def refresh_document(
    candidate: Candidate,
    report: Report,
    pending_deletions: list[Candidate],
    listing: Listing | None = None,
    *,
    stop: threading.Event | None = None,
) -> None:
    """Check one document and act on what comes back. Never raises.

    Removals are appended to `pending_deletions` rather than performed, so the
    pass can weigh them all together against the budget.
    """
    try:
        with document_lock(candidate.source_path):
            _refresh_locked(candidate, report, pending_deletions, listing, stop=stop)
    except DocumentBusy:
        # Another run owns it. Its outcome would be ours.
        report.skipped_locked += 1
    except EmbeddingStopped:
        # A shutdown between chunks, not an outage. Nothing was written and
        # nothing is recorded, so the old chunks stay and the document, still
        # least recently checked, leads the next pass.
        log.info("refresh: stopped mid-document for shutdown: %s", candidate.source_path)
    except Exception as exc:
        log.exception("refresh failed for %s", candidate.source_url)
        report.failed += 1
        report.errors.append(f"{candidate.source_path}: {type(exc).__name__}: {exc}")
        # Recorded on the row, not only counted in a report nobody keeps. A
        # re-index that raises is most often the embedder being down, and
        # without this the document looks untouched: `consecutive_failures`
        # stays 0 and `last_checked` stays old, so the operator report counts
        # it as "not reached this pass", which is also what a window closing
        # early looks like. An outage and a short window must not read alike.
        _record_failure(candidate, f"{type(exc).__name__}: {exc}")


def _refresh_locked(
    candidate: Candidate,
    report: Report,
    pending_deletions: list[Candidate],
    listing: Listing | None = None,
    *,
    stop: threading.Event | None = None,
) -> None:
    report.checked += 1

    # The cheapest answer available. One sitemap request already told us when
    # every page changed, so a document whose advertised date has not moved
    # needs no request of its own at all.
    #
    # Only when we have a date to compare against on both sides. A document
    # that has never been checked, or one the sitemap gives no date for, falls
    # through to the conditional request, because `lastmod` is a hint and a
    # source that stopped updating it would otherwise freeze the corpus.
    if (
        listing is not None
        and listing.lastmod
        and candidate.sitemap_lastmod
        and listing.lastmod == candidate.sitemap_lastmod
    ):
        report.unchanged += 1
        report.skipped_by_lastmod += 1
        _record_check(candidate)
        return

    # The conditional request has to go to whatever was indexed, because the
    # ETag we stored came from that URL and means nothing at the other one.
    target, is_markdown = fetch_target(candidate.source_url or candidate.source_path)

    result = conditional_get(
        target,
        etag=candidate.etag,
        last_modified=candidate.last_modified,
        # A page a web search surfaced gets the ingestion pipeline's redirect
        # and address rules; the knowledge base does not need them.
        external=candidate.origin == EXTERNAL_ORIGIN,
    )

    if result.outcome is Outcome.UNCHANGED:
        report.unchanged += 1
        _record_check(candidate)
        return

    if result.outcome is Outcome.FAILED:
        report.failed += 1
        _record_failure(candidate, result.detail)
        return

    if result.outcome is Outcome.MISSING:
        report.missing += 1
        misses = _record_missing(candidate)

        if _ready_to_delete(candidate, misses):
            # Not removed here. Deletions are decided once, at the end of the
            # pass, when the total is known: "this run proposes removing 3 of
            # 2,000" and "this run proposes removing 2,000 of 2,000" need
            # different answers, and one document at a time cannot tell them
            # apart.
            pending_deletions.append(candidate)
        return

    # A 200. The headers said something changed; the hash decides whether
    # anything actually did.
    text = _to_markdown(
        result.html,
        candidate.source_url or candidate.source_path,
        is_markdown=is_markdown,
        origin=candidate.origin,
    )
    if text is None:
        report.failed += 1
        _record_failure(candidate, "no extractable content")
        return

    digest = content_digest(text)

    if digest == candidate.content_hash:
        # Common, and the reason the hash exists. Store the new validators so
        # the next check can be a 304 rather than another download.
        report.unchanged += 1
        _record_check(
            candidate,
            etag=result.etag,
            last_modified=result.last_modified,
            sitemap_lastmod=listing.lastmod if listing else None,
        )
        return

    if not candidate.content_hash and not config.REINDEX_UNPRIMED:
        # Nothing to compare against: this document predates the sweep. Record
        # what the server has now so the next change is detectable, and leave
        # the chunks alone rather than re-embedding a corpus that is presumed
        # current. See REINDEX_UNPRIMED.
        report.primed += 1
        _record_check(
            candidate,
            etag=result.etag,
            last_modified=result.last_modified,
            content_hash=digest,
            sitemap_lastmod=listing.lastmod if listing else None,
        )
        return

    written = _reindex(candidate, text, stop=stop)
    report.reindexed += 1
    report.chunks_written += written
    # chunk_count included, because a re-indexed document routinely produces a
    # different number of chunks than it did before. Leaving it stale would make
    # the inventory disagree with document_chunks, which is the one thing the
    # inventory exists to prevent.
    _record_check(
        candidate,
        etag=result.etag,
        last_modified=result.last_modified,
        content_hash=digest,
        chunk_count=written,
        sitemap_lastmod=listing.lastmod if listing else None,
        touch_indexed=True,
    )
    log.info("reindexed %s (%d chunks)", candidate.source_path, written)


def fetch_target(url: str) -> tuple[str, bool]:
    """What to actually request for `url`, and whether it will be markdown.

    Hosts in MARKDOWN_HOSTS serve a page's markdown source at the same URL with
    a .md suffix. Asking for that rather than the HTML is how the developer
    docs were indexed in the first place, so it is how they have to be
    refreshed.
    """
    host = urlsplit(url).netloc.lower()
    if host in config.MARKDOWN_HOSTS and not url.endswith(".md"):
        return f"{url}.md", True
    return url, url.endswith(".md")


# Documents the deep-search fallback ingested. Their pages are arbitrary and
# their text is produced by ingestion_pipeline rather than by the HubSpot
# scraper. Matches embed.COLLECTION, which is what that pipeline stamps on them.
EXTERNAL_ORIGIN = "external_evidence"


def _to_markdown(
    body: str, url: str, *, is_markdown: bool, origin: str = ""
) -> str | None:
    """The page's own text, produced the way the document it replaces was.

    Three sources, three ways in, and the right one is decided by where the
    document came from rather than guessed from its content:

        developers.hubspot.com    serves markdown already, nothing to extract
        knowledge.hubspot.com     HubSpot's own #post-body, via markdownify
        the deep-search fallback  an arbitrary page, through the pipeline that
                                  ingested it

    Each then goes through the cleaner its own pipeline used. Getting this wrong
    is not cosmetic in either direction: the generic extractor on a
    knowledge-base article produced 83% of it and a document 393 characters
    shorter than the one it would have replaced, and the HubSpot extractor on an
    arbitrary page finds no `#post-body` and produces nothing at all.
    """
    if is_markdown:
        return preprocess_markdown(body).strip() or None

    if origin == EXTERNAL_ORIGIN:
        # Whatever the fallback fetched. Those pages have no shape in common, so
        # this is the generic article extraction plus that pipeline's own
        # cleaner, which is exactly what put the document in the index.
        return (clean_external_page(body, url) or "").strip() or None

    article = extract_knowledge_article(body, url)
    if article is None:
        # No article body. A topic landing page, which the scraper refuses to
        # write too. Returning None is what stops a real document being
        # replaced with an empty one.
        return None

    # Title then body, which is the shape the indexed files have. The scraper's
    # own writing.render() builds the same thing under YAML front matter that
    # the corpus does not carry, so the two lines are here rather than there.
    return preprocess_markdown(f"# {article.title}\n\n{article.body}").strip() or None


def _reindex(candidate: Candidate, text: str, *, stop: threading.Event | None = None) -> int:
    """Chunk, embed and swap in the new version. Returns chunks written.

    Every stage here already existed. `replace_file_into_db` in particular was
    written for this path and documents why an upsert alone is not enough: a
    document that got shorter leaves surplus chunks behind, still retrievable
    and still citable, describing a version that no longer exists.
    """
    document = ExternalDocument(
        url=candidate.source_url or candidate.source_path,
        title=candidate.title,
    )

    page_path = store_markdown(
        document.key,
        text,
        source_url=candidate.source_url or candidate.source_path,
        title=candidate.title,
    )
    if page_path is None:
        # store_markdown refuses empty text and text with no source_url. Either
        # way there is nothing worth swapping in, and replacing a real document
        # with nothing is the one outcome worse than leaving it stale.
        raise RuntimeError(f"refusing to index an empty page: {candidate.source_path}")

    chunk_path = chunk_file(page_path)
    if chunk_path is None:
        raise RuntimeError(f"chunking produced nothing for {candidate.source_path}")

    embedded_path = embed_chunk_file(
        chunk_path, collection=candidate.collection, title=candidate.title, stop=stop
    )
    if embedded_path is None:
        # embed_chunk_file swallows the Ollama error and returns None, so this
        # cannot tell "the model is down" from "the file was empty". Raising
        # leaves the existing chunks in place and lets the next pass try again,
        # which is right either way.
        raise RuntimeError(f"embedding produced nothing for {candidate.source_path}")

    return replace_file_into_db(
        embedded_path,
        inventory.dsn(),
        collection=candidate.collection,
        source_path=candidate.source_path,
    )


# ------------------------------------------------------------ one collection


def refresh_collection(
    collection: str,
    *,
    max_checks: int | None = None,
    max_reindex: int | None = None,
    delay: float | None = None,
    deadline: "datetime | None" = None,
    stop: threading.Event | None = None,
) -> Report:
    """One pass over one collection.

    Bounded twice: by how many documents it may look at, and by how many it may
    rewrite. The second is the one that matters, because a check is a request
    and a rewrite is a re-embed.

    `stop` is the process shutting down. The pass runs on a worker thread,
    which an asyncio cancel cannot reach, so without it a reload waited out the
    whole shutdown grace period and then abandoned a thread still writing.
    Checked between documents, like the deadline, so a document is never left
    half re-indexed.
    """
    # None means no bound, for both. The pass is bounded by the window instead,
    # which is what the count was really standing in for, so "how many" is now
    # a ceiling somebody chose rather than the normal case.
    max_checks = config.MAX_CHECKS_PER_RUN if max_checks is None else max_checks
    max_reindex = config.MAX_REINDEX_PER_RUN if max_reindex is None else max_reindex
    delay = config.DELAY_BETWEEN_DOCUMENTS if delay is None else delay

    report = Report(collection=collection)
    work = candidates(collection, limit=max_checks)

    # One request that describes when every knowledge-base page last changed.
    # Its absence is survivable: without it every document falls through to its
    # own conditional request, which is what the sweep did before and still
    # works, only more expensively.
    listings = _sitemap_for(collection)

    if listings:
        report.discovered = _ingest_new_articles(
            collection,
            listings,
            report,
            limit=None if max_reindex is None else max_reindex - report.reindexed,
            stop=stop,
        )

    if not work:
        log.info("refresh: nothing to check in %s", collection)
        return report

    total = live_document_count(collection)
    # At least one, so a small collection is not frozen. Five percent of ten
    # documents is zero, and a budget of zero would mean a page that genuinely
    # went away kept serving stale chunks forever. The guard exists to stop mass
    # deletion, not to stop maintenance.
    budget = max(1, int(total * config.MAX_DELETE_FRACTION))

    log.info(
        "refresh: %d document(s) to check in %s, deletion budget %d of %d",
        len(work),
        collection,
        budget,
        total,
    )

    pending_deletions: list[Candidate] = []

    for candidate in work:
        if max_reindex is not None and report.reindexed >= max_reindex:
            report.stopped_early = f"re-index ceiling of {max_reindex} reached"
            log.info(
                "refresh: reached the re-index ceiling of %d for %s, stopping "
                "this pass; the rest resume next pass",
                max_reindex,
                collection,
            )
            break

        if deadline is not None and datetime.now() >= deadline:
            # The reason the sweep waits for the weekend at all. Whatever is
            # left sorts to the front next time, because `candidates` orders by
            # least-recently-checked.
            remaining = len(work) - report.checked
            report.stopped_early = f"window closed with {remaining} document(s) unchecked"
            log.warning(
                "refresh: the window closed during %s with %d document(s) "
                "unchecked; they lead the next pass",
                collection,
                remaining,
            )
            break

        if stop is not None and stop.is_set():
            remaining = len(work) - report.checked
            report.stopped_early = f"shutting down with {remaining} document(s) unchecked"
            log.info(
                "refresh: stopping %s for shutdown with %d document(s) unchecked; "
                "they lead the next pass",
                collection,
                remaining,
            )
            break

        refresh_document(
            candidate,
            report,
            pending_deletions,
            listings.get(candidate.source_path) if listings else None,
            stop=stop,
        )

        # A shutdown cuts the pause short instead of sleeping through it.
        if delay:
            if stop is not None:
                stop.wait(delay)
            else:
                time.sleep(delay)

    _apply_deletions(pending_deletions, report, budget=budget)

    log.info("refresh finished %s", report.summary())
    return report


def _describes_this_collection(collection: str) -> bool:
    """Whether the knowledge-base sitemap is about this collection at all.

    Asked of the data rather than a configured list, because getting it wrong
    is expensive in a way that is easy to miss: the sitemap advertises 1,844
    knowledge.hubspot.com articles, and a collection it does not describe sees
    every one of them as an article it is missing. A first run against
    `clickup_internal` would have started indexing HubSpot's knowledge base
    into it, and a test collection did exactly that before this check existed.

    A collection qualifies only if it already holds documents from that host.
    Additions are then genuinely additions to something, never a foreign corpus
    arriving somewhere it does not belong.
    """
    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM ingested_documents
                 WHERE collection = %s AND source_path LIKE %s
            )
            """,
            (collection, f"{discovery.BASE_URL}/%"),
        )
        row = cur.fetchone()
        return bool(row and row[0])


def _sitemap_for(collection: str) -> dict[str, Listing]:
    """The source's sitemap, when it has one that describes this collection.

    Only the knowledge base publishes one that maps onto what is indexed.
    developers.hubspot.com is served from llms.txt and answers conditional
    requests properly, so it needs no equivalent.

    Never raises. A sitemap that cannot be fetched costs efficiency, not
    correctness: every document falls back to its own conditional request,
    which is what the sweep did before it had one.
    """
    if not config.USE_SITEMAP:
        return {}

    if not _describes_this_collection(collection):
        return {}

    try:
        return fetch_sitemap()
    except Exception:
        log.warning(
            "refresh: could not read the sitemap for %s, falling back to a "
            "conditional request per document",
            collection,
            exc_info=True,
        )
        return {}


def _ingest_new_articles(
    collection: str,
    listings: dict[str, Listing],
    report: Report,
    *,
    limit: int | None,
    stop: threading.Event | None = None,
) -> int:
    """Index articles the source publishes and the corpus has never seen.

    FR-22's other half: additions come from diffing the sitemap. Without this
    the corpus only ever gets staler, because a page published after the
    original scrape has no inventory row and nothing would ever look for it.

    Capped by the same re-index budget as everything else, because indexing a
    new article costs exactly as much as re-indexing a changed one, and a
    source that publishes two hundred pages in a week should not take the
    machine for the whole weekend.
    """
    if limit is not None and limit <= 0:
        return 0

    with psycopg.connect(inventory.dsn()) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT source_path FROM ingested_documents WHERE collection = %s",
            (collection,),
        )
        known = {row[0] for row in cur.fetchall()}

    fresh = [url for url in sorted(listings) if url not in known]
    if not fresh:
        return 0

    # "entries", not "articles". Most of these are landing pages that will
    # never produce a document, and calling the count a backlog of missing
    # articles reads as a corpus far further behind than it is.
    log.info(
        "refresh: %d sitemap entr%s in %s have no document yet; indexing the "
        "ones that turn out to be articles, %s",
        len(fresh),
        "y" if len(fresh) == 1 else "ies",
        collection,
        "however many that is" if limit is None else f"up to {limit}",
    )

    added = 0
    for url in fresh:
        # The budget counts documents actually indexed, never candidates tried.
        # Most of what the sitemap lists and the corpus lacks is not an article
        # at all: topic landing pages have no article body, `_index_new`
        # returns 0 for them, and on knowledge.hubspot.com they outnumber the
        # real additions and sort ahead of them. Slicing the candidates instead
        # spent the whole budget on pages that can never be indexed, so a pass
        # with any budget set indexed nothing, every time, and said so nowhere.
        if limit is not None and added >= limit:
            break
        if stop is not None and stop.is_set():
            break

        listing = listings[url]
        candidate = Candidate(
            collection=collection,
            source_path=url,
            source_url=url,
            content_hash="",
            etag="",
            last_modified="",
            consecutive_missing=0,
            first_missing_at=None,
            title="",
            origin=collection,
            sensitivity="internal",
            sitemap_lastmod="",
        )

        try:
            with document_lock(url):
                written = _index_new(candidate, listing, stop=stop)
        except DocumentBusy:
            continue
        except EmbeddingStopped:
            # Shutting down: not an error, and nothing was written.
            break
        except Exception as exc:
            log.warning("refresh: could not index new article %s: %s", url, exc)
            report.errors.append(f"{url}: {type(exc).__name__}: {exc}")
            continue

        if written:
            added += 1
            report.chunks_written += written

    return added


def _index_new(
    candidate: Candidate, listing: Listing, *, stop: threading.Event | None = None
) -> int:
    """Fetch, clean, chunk, embed and record an article for the first time."""
    target, is_markdown = fetch_target(candidate.source_url)
    result = conditional_get(target)

    if result.outcome is not Outcome.CHANGED:
        # A sitemap entry that does not resolve is not worth an inventory row.
        return 0

    text = _to_markdown(
        result.html,
        candidate.source_url,
        is_markdown=is_markdown,
        origin=candidate.origin,
    )
    if text is None:
        # A topic landing page rather than an article. The scraper refuses
        # these too, and an empty document in the index is retrievable and
        # says nothing.
        return 0

    written = _reindex(candidate, text, stop=stop)

    inventory.record(
        collection=candidate.collection,
        source_path=candidate.source_path,
        document_key=candidate.source_path,
        source_url=candidate.source_url,
        title=candidate.title,
        content_hash=content_digest(text),
        chunk_count=written,
        origin=candidate.origin,
        sensitivity=candidate.sensitivity,
    )
    _record_check(
        candidate,
        etag=result.etag,
        last_modified=result.last_modified,
        content_hash=content_digest(text),
        chunk_count=written,
        sitemap_lastmod=listing.lastmod,
        touch_indexed=True,
    )

    log.info("refresh: indexed new article %s (%d chunks)", candidate.source_path, written)
    return written


def _apply_deletions(
    pending: list[Candidate], report: Report, *, budget: int
) -> None:
    """Remove the documents this pass confirmed gone, or none of them.

    All or nothing, deliberately. A source that starts answering 404 for
    everything after a bad deploy proposes removing the entire corpus, and the
    honest response to that is to remove none of it and say so loudly. Partial
    compliance would delete `budget` real documents for no reason and leave
    somebody reconstructing which.

    The counters stay where they are either way, so once a human has looked and
    the source is genuinely smaller, the next pass removes them.
    """
    if not pending:
        return

    if len(pending) > budget:
        report.deletions_withheld = len(pending)
        log.error(
            "refresh: withheld %d deletion(s) in %s. That is more than the %d "
            "this pass was allowed (%.0f%% of the collection), which is a "
            "source problem far more often than it is %d genuine removals. "
            "Nothing was removed. First: %s",
            len(pending),
            report.collection,
            budget,
            config.MAX_DELETE_FRACTION * 100,
            len(pending),
            pending[0].source_path,
        )
        return

    for candidate in pending:
        _soft_delete(candidate)
        report.deleted += 1
        log.info("soft-deleted %s, confirmed missing", candidate.source_path)


def refresh_all(
    collections: tuple[str, ...] | None = None,
    *,
    deadline: "datetime | None" = None,
    stop: threading.Event | None = None,
) -> list[Report]:
    """One pass over every configured collection, until `stop` is set."""
    reports: list[Report] = []
    for collection in collections or config.COLLECTIONS:
        if stop is not None and stop.is_set():
            break
        reports.append(refresh_collection(collection, deadline=deadline, stop=stop))
    return reports
