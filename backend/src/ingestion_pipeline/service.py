"""Ingest reviewed external evidence into the Vault database.

One document at a time, each one locked, each stage reading one named file and
writing one named file:

    ReviewedExternalEvidence[]
        -> group by document key (one entry per link)
        -> for each document, holding its lock:
             fetch   one URL   -> one markdown page, main content only
             chunk   one file  -> one chunk report
             embed   one file  -> one JSON
             load    one JSON  -> delete this link's old chunks,
                                  then insert the new ones
             ledger write

Nothing in that path lists a directory, so the work a request does is
proportional to the evidence it was handed and not to the size of the corpus.

What gets indexed is the page's own text, not a model's paraphrase of it and not
the reviewer's text. scrape.py extracts the article from the HTML and drops
navigation, sidebars, footers, banners and images; preprocess_markdown.py
removes the markup that survives that. A citation therefore resolves to words
the page actually contains, which a paraphrase cannot promise.

There is no model in this pipeline. Claude reviews the search results upstream,
in the answer path, and its text is the answer's evidence rather than the
corpus. Summarising each page into the index was tried and removed: the summary
was written for one question but stored under a key derived from the page, so a
second question about the same page overwrote the first one's entry and the
work could never be reused.

Only new links are ingested. A URL already present in the index is skipped
before anything is fetched, so a question that surfaces a page the Vault already
holds costs one indexed lookup and nothing else.

Refreshing a page that has already been ingested is deliberately not here.
Internal documents need the same check, so it belongs in one sweep over the
whole corpus rather than duplicated per source and paid for by whoever happens
to ask a question. See load_file_into_db for what that sweep will have to do
differently, which is more than calling it again.

Failure policy: a document that fails any stage is reported and skipped, and the
rest of the request continues. A document another run is already ingesting is
skipped immediately rather than waited for, because the other run produces the
same rows.
"""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from claude.model import ReviewedExternalEvidence
from timing import elapsed_ms, log_timing

from ingestion_pipeline.chunk import chunk_file
from ingestion_pipeline.document import (
    ExternalDocument,
    content_hash,
    group_reviews,
    normal_url,
    page_body,
    write_ledger,
)
from ingestion_pipeline.embed import COLLECTION, embed_chunk_file
from ingestion_pipeline.load_embeddings import (
    DEFAULT_DSN,
    load_file_into_db,
    source_is_indexed,
)
from ingestion_pipeline import inventory
from ingestion_pipeline.locks import DocumentBusy, document_lock
from ingestion_pipeline.provenance import FETCHED, admit
from ingestion_pipeline.scrape import scrape_url

log = logging.getLogger(__name__)

# Documents are independent once grouped, so they overlap. Kept small: every
# worker eventually queues behind the one Ollama instance, and the deep-search
# budget is 40 s (PRD section 13), which one document at a time would not meet.
MAX_CONCURRENT_DOCUMENTS = int(os.environ.get("INGEST_MAX_CONCURRENCY", "4"))


def _dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


def _ingest_document(document: ExternalDocument, dsn: str) -> int:
    """Run one document through the pipeline. Returns chunks written to the DB.

    Never raises for a document that fails. A document that cannot be ingested
    is reported and counted as zero, so one bad URL cannot take down the rest
    of the request or fail the graph node that called us.

    A document that is not *allowed* in is different, and raises. That is not
    an outage to absorb, it is a caller asking for something the corpus rule
    forbids, and swallowing it would leave them believing the index holds
    something it does not. The check runs outside the barrier below for exactly
    that reason.
    """
    admit(document.provenance, key=document.key)

    try:
        with document_lock(document.key):
            return _run_stages(document, dsn)
    except DocumentBusy:
        # Another run owns this document. Its result is the same as ours would
        # be, so this is a skip, not a failure.
        log.info("already being ingested elsewhere, skipping: %s", document.key)
        return 0
    except Exception:
        # Last-resort barrier. Logged with a traceback because anything landing
        # here is either an outage that outlasted its retries or our bug, and
        # both need to be visible rather than swallowed into a zero.
        log.exception("ingest failed for %s", document.url)
        return 0


def _reusable_embeddings(document: ExternalDocument, page_path: Path) -> Path | None:
    """The previous run's embeddings, when they still match this text.

    Re-embedding identical text repeats the single most expensive stage against
    the same Ollama that is serving live answers. The vectors are still reloaded
    into the database afterwards, so the replace-then-insert behaviour is
    unaffected: this skips recomputing them, not rewriting them.
    """
    embedded_path = document.embedded_path

    try:
        if embedded_path.stat().st_mtime >= page_path.stat().st_mtime:
            log.info("reusing embeddings from a previous run: %s", embedded_path.name)
            return embedded_path
    except FileNotFoundError:
        pass

    return None


def _discard_working_files(document: ExternalDocument) -> None:
    """Remove the intermediate files once the database owns this document.

    Called only after the load commits and the ledger is written. From that
    moment `source_is_indexed` answers True for this URL, so `_run_stages`
    returns at its first line and never looks at these files again: keeping
    them costs disk forever and buys nothing.

    Everything that makes them useful happens earlier. A run that fails at any
    stage leaves them in place, and the next attempt resumes from the page it
    already fetched and the vectors it already computed. Only the successful
    path clears up after itself.

    The ledger is deliberately not removed. It is small, and it records what
    text was indexed, which is what a freshness sweep needs to decide whether
    the page has changed since.
    """
    for path in (
        document.fetched_path,
        document.chunk_path,
        document.embedded_path,
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError as err:
            # Never fatal. The document is in the index either way; a file left
            # behind is untidy, not wrong.
            log.warning("could not remove %s: %s", path.name, err)


def _run_stages(document: ExternalDocument, dsn: str) -> int:
    # Six stages, and the expensive one depends entirely on which path is
    # taken: an already-indexed URL costs one query, a new one costs a network
    # fetch plus an embedding call per chunk. Each stage is measured so the two
    # cases are distinguishable in the log rather than by inference.
    #
    # This runs on an ingestion worker thread, which does not inherit the
    # request's context, so these lines carry no trace id. They are still
    # joinable by time and by `key`, which is the document's own hash.
    started = time.perf_counter()
    stages: dict[str, int] = {}

    def stage(name: str, mark: float) -> None:
        stages[f"{name}_ms"] = elapsed_ms(mark)

    def report(outcome: str, chunks: int = 0) -> None:
        log_timing(
            "ingest_document",
            key=document.key,
            outcome=outcome,
            chunks=chunks,
            **stages,
            total_ms=elapsed_ms(started),
            status="ok",
        )

    # A URL already in the index is done. Not fetched, not chunked, not
    # embedded, not written. Deciding that an indexed page has gone stale needs
    # to happen for internal documents too, so it belongs in one sweep over the
    # whole corpus rather than in the path a person is waiting on.
    # Anywhere in the index, not just in this collection. A page the Vault
    # already holds as an internal document is not external evidence: ingesting
    # it again gives retrieval two copies of one article, drifting apart as each
    # is maintained by a different pipeline, and a citation that could resolve
    # to either.
    if source_is_indexed(dsn, None, document.url):
        log.info("already indexed, skipping: %s", document.key)
        report("already_indexed")
        return 0

    mark = time.perf_counter()
    page_path = scrape_url(document.url)
    stage("fetch", mark)

    if page_path is None:
        report("fetch_failed")
        return 0

    # The body rather than the whole file: `fetched_at` in the front matter
    # moves on every write, and a hash that changes every run records nothing.
    body = page_body(page_path)
    if not body or not body.strip():
        log.warning("fetched page is empty: %s", page_path.name)
        report("empty_page")
        return 0

    source_hash = content_hash(body)
    embedded_path = _reusable_embeddings(document, page_path)
    reused = embedded_path is not None

    if embedded_path is None:
        embedded_path = _embed(document, page_path)
        if embedded_path is None:
            report("embed_failed")
            return 0

    # Before the chunks, with no hash. The chunks and this row are two
    # transactions, and a process that died between them left a page that was
    # retrievable, skipped by every later request as already indexed, and
    # invisible to the weekend sweep, which reads only this table. A row with no
    # hash is one the sweep primes: it records the live hash and keeps the
    # chunks. Filled in below once the chunks are committed.
    _record_inventory(document, dsn, content_hash="", chunk_count=0)

    try:
        chunk_count = load_file_into_db(embedded_path, dsn)
    except (ValueError, KeyError, TypeError) as err:
        # A reused file that does not load, usually one a killed run left half
        # written. Reused as it was, it failed the same way on every later
        # request, and the page could never be indexed again.
        if not reused:
            raise
        log.warning(
            "cached embeddings for %s did not load (%s), embedding again",
            document.key,
            type(err).__name__,
        )
        embedded_path.unlink(missing_ok=True)
        embedded_path = _embed(document, page_path)
        if embedded_path is None:
            return 0
        chunk_count = load_file_into_db(embedded_path, dsn)

    # Written only after the upsert commits, so the ledger means "this exact
    # text is in the database" rather than "these files exist".
    write_ledger(document, source_hash, chunk_count)

    # And the inventory, which is the ledger the weekend sweep reads. Without a
    # row here the page is retrievable and permanently unmaintained: the sweep
    # iterates ingested_documents, so a document missing from it is never
    # re-checked, and external_evidence would sit at whatever a page said on the
    # day one question happened to surface it.
    #
    # `source_hash` rather than empty. Both pipelines clean an arbitrary page
    # with the same `_clean_markdown` and now hash with the same function, so
    # the hash written here is the one the sweep will compute for an unchanged
    # page. Recorded at ingest, a page is change-detectable straight away
    # instead of waiting for a weekend to prime it, and that weekend costs one
    # fewer request.
    #
    # The exception is a page that reached the index through the Tavily
    # fallback, which is a different extractor. Its hash will not match, so the
    # first sweep re-indexes it once and it is stable after that. That is the
    # correct outcome anyway: the sweep can only maintain what it can re-derive.
    #
    # `origin` is what routes the refresh back through this pipeline's own
    # cleaner instead of the HubSpot article extractor, which finds no
    # `#post-body` on an arbitrary page and would extract nothing.
    _record_inventory(document, dsn, content_hash=source_hash, chunk_count=chunk_count)

    # The database is now the authority for this URL, so the working files
    # have no remaining reader. Only after success: a failed run keeps them for
    # the next attempt, which is what the recovery above relies on.
    _discard_working_files(document)

    log.info("ingested %s (%d chunks)", document.key, chunk_count)
    report("ingested", chunk_count)

    return chunk_count


def _embed(document: ExternalDocument, page_path: Path) -> Path | None:
    """Chunk and embed the fetched page. None when either stage produced nothing."""
    chunk_path = chunk_file(page_path)
    if chunk_path is None:
        return None
    return embed_chunk_file(chunk_path, title=document.title)


def _record_inventory(
    document: ExternalDocument, dsn: str, *, content_hash: str, chunk_count: int
) -> None:
    inventory.record(
        collection=COLLECTION,
        source_path=document.url,
        document_key=document.key,
        source_url=document.url,
        title=document.title,
        content_hash=content_hash,
        chunk_count=chunk_count,
        origin=COLLECTION,
        sensitivity="public",
        url=dsn,
    )


def ingest_external_evidence(
    reviews: list[ReviewedExternalEvidence],
    *,
    max_workers: int = MAX_CONCURRENT_DOCUMENTS,
) -> int:
    """Ingest every reviewed page. Returns chunks written by this call.

    The reviews decide which links are worth keeping. Their text is not used
    here: it is the answer's evidence, and what reaches the index is the page.
    """
    try:
        documents = group_reviews(reviews)
    except Exception:
        # Malformed review objects are the caller's problem, not a reason for
        # the graph node to raise mid-answer.
        log.exception("could not group reviews for ingestion")
        return 0

    if not documents:
        return 0

    dsn = _dsn()
    log.info("ingesting %d external document(s)", len(documents))
    started = time.perf_counter()

    if len(documents) == 1:
        count = _ingest_document(documents[0], dsn)
        log_timing(
            "ingestion",
            documents=1,
            ingested=1 if count else 0,
            chunks=count,
            total_ms=elapsed_ms(started),
            status="ok",
        )
        return count

    with ThreadPoolExecutor(
        max_workers=max(1, min(max_workers, len(documents))),
        thread_name_prefix="ingest",
    ) as pool:
        counts = list(pool.map(lambda doc: _ingest_document(doc, dsn), documents))

    total = sum(counts)
    log_timing(
        "ingestion",
        documents=len(documents),
        ingested=sum(1 for count in counts if count),
        chunks=total,
        workers=max(1, min(max_workers, len(documents))),
        total_ms=elapsed_ms(started),
        status="ok",
    )
    log.info(
        "ingest finished: %d chunk(s) from %d of %d document(s)",
        total,
        sum(1 for count in counts if count),
        len(documents),
    )
    return total


def ingest_url(url: str, title: str = "") -> int:
    """Single-document entry point for scripts and manual checks."""
    return _ingest_document(ExternalDocument(url=normal_url(url), title=title, provenance=FETCHED), _dsn())


def paths_for(url: str) -> dict[str, Path]:
    """Where a URL's files live. Useful when debugging a stuck document."""
    document = ExternalDocument(url=url, title="")
    return {
        "fetched": document.fetched_path,
        "chunks": document.chunk_path,
        "embedded": document.embedded_path,
        "ledger": document.ledger_path,
    }
