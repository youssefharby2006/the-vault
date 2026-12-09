"""The sweep against a real database, with the network faked.

Fetching is the only thing stubbed. The inventory reads and writes, the counter
arithmetic, the deletion guard and the atomic replace all run for real, because
those are where the damage would happen and a fake would hide it.

Skipped when no database is reachable:

    docker compose exec -T postgres psql -U vault -d vault_db < src/db/inventory.sql
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from refresh import config, sweep
from refresh.discovery import Listing
from refresh.fetch import FetchResult, Outcome

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM information_schema.columns
                 WHERE table_name = 'ingested_documents'
                   AND column_name IN ('etag', 'consecutive_missing', 'status')
                """
            )
            return cur.fetchone()[0] == 3
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with the refresh columns at TEST_DATABASE_URL",
)


@pytest.fixture
def collection(monkeypatch):
    """A collection nobody else is using, removed afterwards."""
    monkeypatch.setenv("DATABASE_URL", DSN)
    name = f"refresh_test_{uuid.uuid4().hex[:10]}"
    yield name
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM ingested_documents WHERE collection = %s", (name,))
        cur.execute("DELETE FROM document_chunks WHERE collection = %s", (name,))
        # The manifest too. Left out, every run of this suite leaves its rows
        # behind in whatever database it ran against, and they accumulate
        # silently because nothing reads the manifest back.
        cur.execute("DELETE FROM ingestion_manifest WHERE collection = %s", (name,))
        conn.commit()


def add_document(
    collection: str,
    path: str,
    *,
    content_hash: str = "known-hash",
    misses: int = 0,
    first_missing_hours_ago: float | None = None,
    origin: str = "test",
) -> None:
    first_missing = (
        datetime.now(timezone.utc) - timedelta(hours=first_missing_hours_ago)
        if first_missing_hours_ago is not None
        else None
    )
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingested_documents (
                collection, source_path, document_key, source_url, title,
                content_hash, chunk_count, origin, consecutive_missing,
                first_missing_at, status
            )
            VALUES (%s, %s, %s, %s, 'A page', %s, 3, %s, %s, %s, 'active')
            """,
            (collection, path, path, path, content_hash, origin, misses, first_missing),
        )
        conn.commit()


def row(collection: str, path: str) -> dict:
    with psycopg.connect(DSN) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                "SELECT * FROM ingested_documents WHERE collection=%s AND source_path=%s",
                (collection, path),
            )
            return dict(cur.fetchone() or {})


def stub_fetch(monkeypatch, result: FetchResult):
    monkeypatch.setattr(sweep, "conditional_get", lambda *a, **k: result)


URL = "https://example.com/page"


class TestUnchanged:
    def test_a_304_costs_nothing_and_records_the_check(self, collection, monkeypatch):
        add_document(collection, URL)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        report = sweep.refresh_collection(collection, delay=0)

        assert (report.unchanged, report.reindexed, report.failed) == (1, 0, 0)
        assert row(collection, URL)["last_checked"] is not None

    def test_a_200_whose_content_matches_is_also_unchanged(
        self, collection, monkeypatch
    ):
        """The reason the hash exists. A server that sends a fresh
        Last-Modified for identical text must not cost a re-embed."""
        text = "<html><body><h1>T</h1><div id='post-body'>the same words</div></body></html>"
        digest = sweep.content_digest(
            sweep._to_markdown(text, URL, is_markdown=False) or ""
        )
        add_document(collection, URL, content_hash=digest)
        stub_fetch(
            monkeypatch,
            FetchResult(
                outcome=Outcome.CHANGED, html=text, etag='W/"new"', status_code=200
            ),
        )

        report = sweep.refresh_collection(collection, delay=0)

        assert report.unchanged == 1
        assert report.reindexed == 0
        # The new validator is stored so the next check can be a cheap 304.
        assert row(collection, URL)["etag"] == 'W/"new"'


class TestOutages:
    def test_a_failure_never_counts_toward_deletion(self, collection, monkeypatch):
        """FR-25. A 5xx or a timeout is an outage, and must not move a document
        one step closer to being removed."""
        add_document(collection, URL)
        stub_fetch(
            monkeypatch,
            FetchResult(outcome=Outcome.FAILED, status_code=503, detail="HTTP 503"),
        )

        report = sweep.refresh_collection(collection, delay=0)
        state = row(collection, URL)

        assert report.failed == 1
        assert state["consecutive_failures"] == 1
        assert state["consecutive_missing"] == 0
        assert state["first_missing_at"] is None
        assert state["status"] == "active"

    def test_repeated_failures_never_delete(self, collection, monkeypatch):
        add_document(collection, URL)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.FAILED, detail="boom"))

        for _ in range(10):
            sweep.refresh_collection(collection, delay=0)

        state = row(collection, URL)
        assert state["status"] == "active"
        assert state["consecutive_failures"] == 10


    def test_a_reindex_that_raises_is_recorded_on_the_row(
        self, collection, monkeypatch
    ):
        """The embedder being down is an outage like any other, and has to
        leave a mark an operator can find. Counted only in a report nobody
        keeps, it reads as a document the pass never reached, which is what a
        window closing early also looks like."""
        add_document(collection, URL, content_hash="stale")
        stub_fetch(
            monkeypatch,
            FetchResult(outcome=Outcome.CHANGED, status_code=200, html="# New\n\nbody"),
        )
        monkeypatch.setattr(sweep, "_to_markdown", lambda *a, **k: "# New\n\nbody")
        monkeypatch.setattr(
            sweep,
            "_reindex",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("embedding produced nothing")),
        )

        report = sweep.refresh_collection(collection, delay=0)
        state = row(collection, URL)

        assert report.failed == 1
        assert state["consecutive_failures"] == 1
        # The version already indexed is kept, and the hash is left stale so
        # the next pass tries the same document again.
        assert state["content_hash"] == "stale"
        assert state["consecutive_missing"] == 0
        assert state["status"] == "active"
        assert "RuntimeError" in state["metadata"]["last_error"]


class TestMissing:
    def test_one_404_counts_but_removes_nothing(self, collection, monkeypatch):
        add_document(collection, URL)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        report = sweep.refresh_collection(collection, delay=0)
        state = row(collection, URL)

        assert report.missing == 1
        assert report.deleted == 0
        assert state["consecutive_missing"] == 1
        assert state["first_missing_at"] is not None
        assert state["status"] == "missing"

    def test_the_first_missing_time_is_not_overwritten(self, collection, monkeypatch):
        """The 72 hours run from when the page first vanished, not from the
        last time somebody noticed."""
        add_document(collection, URL)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        sweep.refresh_collection(collection, delay=0)
        first = row(collection, URL)["first_missing_at"]
        sweep.refresh_collection(collection, delay=0)

        assert row(collection, URL)["first_missing_at"] == first

    def test_enough_misses_over_enough_time_removes_it(self, collection, monkeypatch):
        add_document(collection, URL, misses=2, first_missing_hours_ago=100)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.deleted == 1
        assert row(collection, URL)["status"] == "soft_deleted"

    def test_a_recovered_page_is_forgiven(self, collection, monkeypatch):
        """A page that comes back resets its counters, so an outage that looked
        like a deletion does not leave the document one miss from removal."""
        add_document(collection, URL, misses=2, first_missing_hours_ago=100)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        sweep.refresh_collection(collection, delay=0)
        state = row(collection, URL)

        assert state["consecutive_missing"] == 0
        assert state["first_missing_at"] is None
        assert state["status"] == "active"


class TestDeletionBudget:
    def test_a_source_that_404s_everything_removes_nothing(
        self, collection, monkeypatch
    ):
        """The 5% guard. A bad deploy at the source must not be able to empty
        the corpus, however many confirmed misses it produces."""
        for index in range(10):
            add_document(
                collection,
                f"https://example.com/{index}",
                misses=5,
                first_missing_hours_ago=200,
            )
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        report = sweep.refresh_collection(collection, delay=0)

        # 5% of 10 documents is a budget of zero, so nothing goes.
        assert report.deleted == 0
        assert report.deletions_withheld == 10

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM ingested_documents WHERE collection=%s AND status='soft_deleted'",
                (collection,),
            )
            assert cur.fetchone()[0] == 0


class TestSelfMaintainedOrigins:
    """ClickUp keeps itself current and must be left alone.

    Its documents come from the API with a token; their source_path is the web
    UI URL, which answers an unauthenticated request with 200 and an app shell
    containing no article. The sweep would extract nothing from every one of
    them, every weekend. clickup/sync.py already compares content hashes every
    fifteen minutes and swaps changed tasks atomically, which is both more
    timely and more correct.
    """

    def test_clickup_documents_are_never_picked_up(self, collection):
        add_document(collection, "https://app.clickup.com/t/86cax8w1d", origin="clickup")
        assert sweep.candidates(collection, limit=100) == []

    def test_other_origins_in_the_same_collection_still_are(self, collection):
        """Asked of the row, not the collection: one collection can hold
        documents from more than one origin."""
        add_document(collection, "https://app.clickup.com/t/86cax8w1d", origin="clickup")
        add_document(collection, "https://knowledge.hubspot.com/a", origin="hubspot_docs")

        picked = sweep.candidates(collection, limit=100)

        assert [c.source_path for c in picked] == ["https://knowledge.hubspot.com/a"]

    def test_the_exclusion_is_configurable(self, collection, monkeypatch):
        monkeypatch.setattr(config, "SELF_MAINTAINED_ORIGINS", frozenset())
        add_document(collection, "https://app.clickup.com/t/86cax8w1d", origin="clickup")
        assert len(sweep.candidates(collection, limit=100)) == 1


class TestSitemapScope:
    """The sitemap describes knowledge.hubspot.com and nothing else.

    A collection it does not describe sees all 1,844 of its articles as
    documents it is missing. Before this check existed, a sweep over a test
    collection started indexing HubSpot's knowledge base into it and got 133
    documents in before it was stopped. Against `clickup_internal` it would
    have done the same thing to a real collection.
    """

    def test_a_collection_with_no_knowledge_base_documents_is_out_of_scope(
        self, collection
    ):
        add_document(collection, "https://clickup.example/task/1")
        assert sweep._describes_this_collection(collection) is False

    def test_a_collection_holding_knowledge_base_documents_is_in_scope(
        self, collection
    ):
        add_document(collection, "https://knowledge.hubspot.com/crm/a-page")
        assert sweep._describes_this_collection(collection) is True

    def test_an_out_of_scope_collection_fetches_no_sitemap(
        self, collection, monkeypatch
    ):
        """Not merely ignored afterwards: never requested at all."""
        add_document(collection, "https://clickup.example/task/1")

        def explode():
            raise AssertionError("the sitemap must not be fetched for this collection")

        monkeypatch.setattr(sweep, "fetch_sitemap", explode)
        assert sweep._sitemap_for(collection) == {}

    def test_nothing_is_discovered_for_an_out_of_scope_collection(
        self, collection, monkeypatch
    ):
        add_document(collection, "https://clickup.example/task/1")
        monkeypatch.setattr(
            sweep, "fetch_sitemap", lambda: {"https://knowledge.hubspot.com/x": None}
        )
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.discovered == 0


class TestReportWindowCounts:
    """An addition and a re-index are different events and must be counted
    apart. Lumped together, a collection the deep-search fallback had only just
    filled read as one the sweep was re-embedding wholesale every weekend,
    which is the exact failure the chunk-count checks exist to catch."""

    def _set_dates(self, collection: str, path: str, *, first_seen: str, last_indexed: str):
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ingested_documents
                   SET first_seen = now() - %s::interval,
                       last_indexed = now() - %s::interval
                 WHERE collection = %s AND source_path = %s
                """,
                (first_seen, last_indexed, collection, path),
            )
            conn.commit()

    def test_a_first_ingest_is_not_counted_as_a_re_index(self, collection):
        from refresh import report as report_module

        add_document(collection, "https://example.com/brand-new")
        add_document(collection, "https://example.com/long-standing")
        # Ingested for the first time an hour ago.
        self._set_dates(
            collection, "https://example.com/brand-new",
            first_seen="1 hour", last_indexed="1 hour",
        )
        # Indexed long ago, re-indexed an hour ago.
        self._set_dates(
            collection, "https://example.com/long-standing",
            first_seen="30 days", last_indexed="1 hour",
        )

        state = report_module._fetch(collection, 72)

        assert state.first_seen_in_window == 1
        assert state.reindexed_in_window == 1

    def test_a_document_untouched_this_window_counts_as_neither(self, collection):
        from refresh import report as report_module

        add_document(collection, "https://example.com/quiet")
        self._set_dates(
            collection, "https://example.com/quiet",
            first_seen="30 days", last_indexed="30 days",
        )

        state = report_module._fetch(collection, 72)

        assert state.first_seen_in_window == 0
        assert state.reindexed_in_window == 0


class TestNewArticleBudget:
    """The budget counts what got indexed, not what got tried.

    Most sitemap entries the corpus lacks are not articles. On
    knowledge.hubspot.com the 20 topic landing pages (/crm, /ai, /sales-tools)
    have no article body, produce nothing, and sort alphabetically ahead of the
    real additions. A budget spent on candidates rather than on successes was
    therefore consumed entirely by pages that can never be indexed, so a pass
    with any budget set indexed no new article, on any pass, and reported new 0
    as though the source had published nothing.
    """

    @pytest.fixture(autouse=True)
    def sitemap_on(self, monkeypatch):
        monkeypatch.setattr(config, "USE_SITEMAP", True)

    def _sitemap(self, monkeypatch, urls):
        monkeypatch.setattr(
            sweep, "fetch_sitemap", lambda: {u: Listing(url=u) for u in urls}
        )

    def test_duds_ahead_of_a_real_article_do_not_eat_the_budget(
        self, collection, monkeypatch
    ):
        """Two landing pages sorting first, one real article after them, and a
        budget of one. The article has to be the one that lands."""
        add_document(collection, "https://knowledge.hubspot.com/seed")
        duds = [
            "https://knowledge.hubspot.com/aaa-landing",
            "https://knowledge.hubspot.com/bbb-landing",
        ]
        real = "https://knowledge.hubspot.com/zzz-real-article"
        self._sitemap(monkeypatch, [*duds, real])
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        indexed: list[str] = []

        def index_new(candidate, listing, **_):
            if candidate.source_path in duds:
                return 0  # a landing page: no article body, nothing written
            indexed.append(candidate.source_path)
            return 4

        monkeypatch.setattr(sweep, "_index_new", index_new)

        report = sweep.refresh_collection(collection, max_reindex=1, delay=0)

        assert indexed == [real]
        assert report.discovered == 1

    def test_the_budget_still_caps_what_gets_indexed(self, collection, monkeypatch):
        """Bounding on successes must not mean bounding on nothing."""
        add_document(collection, "https://knowledge.hubspot.com/seed")
        fresh = [f"https://knowledge.hubspot.com/new-{n}" for n in range(6)]
        self._sitemap(monkeypatch, fresh)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))
        monkeypatch.setattr(sweep, "_index_new", lambda candidate, listing, **_: 4)

        report = sweep.refresh_collection(collection, max_reindex=2, delay=0)

        assert report.discovered == 2

    def test_no_budget_indexes_every_article_it_finds(self, collection, monkeypatch):
        add_document(collection, "https://knowledge.hubspot.com/seed")
        fresh = [f"https://knowledge.hubspot.com/new-{n}" for n in range(5)]
        self._sitemap(monkeypatch, fresh)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))
        monkeypatch.setattr(sweep, "_index_new", lambda candidate, listing, **_: 4)

        report = sweep.refresh_collection(collection, delay=0)

        assert report.discovered == 5


class TestSitemapShortCircuit:
    """These need the sitemap switched on regardless of the environment the
    suite happens to run in."""

    @pytest.fixture(autouse=True)
    def sitemap_on(self, monkeypatch):
        monkeypatch.setattr(config, "USE_SITEMAP", True)

    def test_an_unmoved_lastmod_costs_no_request(self, collection, monkeypatch):
        """The whole point of reading the sitemap: most documents are answered
        without a request of their own."""
        url = "https://knowledge.hubspot.com/crm/a-page"
        add_document(collection, url)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE ingested_documents SET sitemap_lastmod='2026-01-01' WHERE source_path=%s",
                (url,),
            )
            conn.commit()

        monkeypatch.setattr(
            sweep,
            "fetch_sitemap",
            lambda: {url: sweep.Listing(url=url, lastmod="2026-01-01")},
        )

        def explode(*args, **kwargs):
            raise AssertionError("no document request should have been made")

        monkeypatch.setattr(sweep, "conditional_get", explode)

        report = sweep.refresh_collection(collection, delay=0)

        assert report.skipped_by_lastmod == 1
        assert report.unchanged == 1

    def test_a_moved_lastmod_still_gets_checked(self, collection, monkeypatch):
        url = "https://knowledge.hubspot.com/crm/a-page"
        add_document(collection, url)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE ingested_documents SET sitemap_lastmod='2026-01-01' WHERE source_path=%s",
                (url,),
            )
            conn.commit()

        monkeypatch.setattr(
            sweep,
            "fetch_sitemap",
            lambda: {url: sweep.Listing(url=url, lastmod="2026-06-01")},
        )
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.skipped_by_lastmod == 0
        assert report.unchanged == 1

    def test_a_document_with_no_recorded_lastmod_is_never_skipped(
        self, collection, monkeypatch
    ):
        """lastmod is a hint. A source that stopped updating it would otherwise
        freeze the corpus."""
        url = "https://knowledge.hubspot.com/crm/a-page"
        add_document(collection, url)  # sitemap_lastmod defaults to ''

        monkeypatch.setattr(
            sweep,
            "fetch_sitemap",
            lambda: {url: sweep.Listing(url=url, lastmod="2026-01-01")},
        )
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.skipped_by_lastmod == 0


class TestDocumentsTheSitemapNoLongerLists:
    """A page dropped from the sitemap must still be checked.

    The worry this answers: if the sweep were driven by the sitemap, a document
    the source had withdrawn would simply not appear in the work list, would
    never be requested, and would keep serving chunks forever with nothing able
    to notice. The loop is driven by `ingested_documents` instead, and the
    sitemap only ever answers *for* a document already in it, so a listing that
    is absent buys the document nothing and it falls through to its own request.
    """

    @pytest.fixture(autouse=True)
    def sitemap_on(self, monkeypatch):
        monkeypatch.setattr(config, "USE_SITEMAP", True)

    def test_a_document_missing_from_the_sitemap_is_still_requested(
        self, collection, monkeypatch
    ):
        gone = "https://knowledge.hubspot.com/crm/withdrawn"
        add_document(collection, gone)
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE ingested_documents SET sitemap_lastmod='2026-01-01' "
                "WHERE source_path=%s",
                (gone,),
            )
            conn.commit()

        # The sitemap still lists another page, but not this one.
        monkeypatch.setattr(
            sweep,
            "fetch_sitemap",
            lambda: {
                "https://knowledge.hubspot.com/crm/still-here": sweep.Listing(
                    url="https://knowledge.hubspot.com/crm/still-here",
                    lastmod="2026-01-01",
                )
            },
        )
        monkeypatch.setattr(sweep, "_ingest_new_articles", lambda *a, **k: 0)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.checked == 1, "the document was never looked at"
        assert report.skipped_by_lastmod == 0, "an absent listing must not short-circuit"
        assert report.missing == 1

    def test_its_disappearance_is_recorded_and_counts_toward_removal(
        self, collection, monkeypatch
    ):
        """Not merely requested: the 404 has to advance the same counters a
        normally-listed page would, or it can never be removed."""
        gone = "https://knowledge.hubspot.com/crm/withdrawn"
        add_document(collection, gone)

        monkeypatch.setattr(sweep, "fetch_sitemap", lambda: {})
        monkeypatch.setattr(sweep, "_ingest_new_articles", lambda *a, **k: 0)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.MISSING, status_code=404))

        sweep.refresh_collection(collection, delay=0)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT consecutive_missing, first_missing_at IS NOT NULL, status "
                "FROM ingested_documents WHERE source_path=%s",
                (gone,),
            )
            misses, first_seen, status = cur.fetchone()

        assert misses == 1
        assert first_seen, "nothing would ever satisfy the 72-hour condition"
        assert status == "missing"

    def test_a_page_still_serving_200_is_not_treated_as_gone(
        self, collection, monkeypatch
    ):
        """Absence from the sitemap is not itself evidence of deletion. An
        unlisted page that still answers is unlisted, not withdrawn, and
        removing it would delete a live document on a publishing decision."""
        url = "https://knowledge.hubspot.com/crm/unlisted"
        add_document(collection, url)

        monkeypatch.setattr(sweep, "fetch_sitemap", lambda: {})
        monkeypatch.setattr(sweep, "_ingest_new_articles", lambda *a, **k: 0)
        stub_fetch(monkeypatch, FetchResult(outcome=Outcome.UNCHANGED, status_code=304))

        report = sweep.refresh_collection(collection, delay=0)

        assert report.missing == 0
        assert report.unchanged == 1


class TestPriming:
    def test_a_document_with_no_hash_is_primed_not_reindexed(
        self, collection, monkeypatch
    ):
        """Every document indexed before this pipeline existed has no hash.
        Re-embedding all of them would be correct and ruinous, so the first
        check records what the server has and leaves the chunks alone."""
        add_document(collection, URL, content_hash="")
        stub_fetch(
            monkeypatch,
            FetchResult(
                outcome=Outcome.CHANGED,
                html="<html><body><h1>T</h1><div id='post-body'>some words here</div></body></html>",
                etag='W/"1"',
                status_code=200,
            ),
        )

        report = sweep.refresh_collection(collection, delay=0)
        state = row(collection, URL)

        assert report.primed == 1
        assert report.reindexed == 0
        assert state["content_hash"] != ""
        # last_indexed untouched: nothing was written to document_chunks.
        assert state["chunk_count"] == 3

    def test_priming_can_be_turned_into_a_full_reindex(
        self, collection, monkeypatch
    ):
        monkeypatch.setattr(config, "REINDEX_UNPRIMED", True)
        add_document(collection, URL, content_hash="")
        stub_fetch(
            monkeypatch,
            FetchResult(
                outcome=Outcome.CHANGED,
                html="<html><body><h1>T</h1><div id='post-body'>some words here</div></body></html>",
                status_code=200,
            ),
        )
        # The re-index itself needs Ollama; stubbed, because what is being
        # tested is the decision to take that path, not the embedding.
        monkeypatch.setattr(sweep, "_reindex", lambda candidate, text, **_: 4)

        report = sweep.refresh_collection(collection, delay=0)

        assert report.primed == 0
        assert report.reindexed == 1
        assert row(collection, URL)["chunk_count"] == 4


class TestUnboundedByDefault:
    """A pass re-indexes everything that changed.

    It used to stop after 200, which left the rest for the following weekend and
    meant a source republishing faster than that was never caught up with. The
    count was also, unnamed, what kept a long pass out of Monday morning; that
    job belongs to the window now, which bounds the pass for the reason that
    actually matters.
    """

    def _five_changed(self, collection, monkeypatch):
        for index in range(5):
            add_document(collection, f"https://example.com/{index}", content_hash="old")
        stub_fetch(
            monkeypatch,
            FetchResult(
                outcome=Outcome.CHANGED,
                html="<html><body><h1>T</h1><div id='post-body'>brand new words</div></body></html>",
                status_code=200,
            ),
        )
        monkeypatch.setattr(sweep, "_reindex", lambda candidate, text, **_: 2)

    def test_no_ceiling_reindexes_everything(self, collection, monkeypatch):
        self._five_changed(collection, monkeypatch)
        monkeypatch.setattr(config, "MAX_REINDEX_PER_RUN", None)

        report = sweep.refresh_collection(collection, delay=0)

        assert report.reindexed == 5
        assert report.stopped_early == ""

    def test_a_closed_window_stops_the_pass(self, collection, monkeypatch):
        """The bound that replaced the count. Re-embedding competes with the
        model serving answers, so the pass must not outlive its window."""
        self._five_changed(collection, monkeypatch)
        monkeypatch.setattr(config, "MAX_REINDEX_PER_RUN", None)

        # A deadline already past: nothing should be processed at all.
        past = datetime.now() - timedelta(hours=1)
        report = sweep.refresh_collection(collection, delay=0, deadline=past)

        assert report.reindexed == 0
        assert report.checked == 0
        assert "window closed" in report.stopped_early

    def test_a_deadline_in_the_future_does_not_stop_it(self, collection, monkeypatch):
        self._five_changed(collection, monkeypatch)
        monkeypatch.setattr(config, "MAX_REINDEX_PER_RUN", None)

        future = datetime.now() + timedelta(hours=4)
        report = sweep.refresh_collection(collection, delay=0, deadline=future)

        assert report.reindexed == 5
        assert report.stopped_early == ""

    def test_a_hand_run_pass_has_no_deadline(self, collection, monkeypatch):
        """The CLI runs outside the window on purpose. Only the scheduler
        supplies a deadline, so running one by hand on a Tuesday is not
        immediately cut short."""
        self._five_changed(collection, monkeypatch)
        monkeypatch.setattr(config, "MAX_REINDEX_PER_RUN", None)

        report = sweep.refresh_collection(collection, delay=0)  # deadline omitted

        assert report.reindexed == 5

    def test_stopping_early_is_never_silent(self, collection, monkeypatch):
        """A pass that stopped is not a pass that found nothing more."""
        self._five_changed(collection, monkeypatch)

        report = sweep.refresh_collection(collection, delay=0, max_reindex=2)

        assert "ceiling" in report.stopped_early
        assert "stopped early" in report.summary()


class TestCaps:
    def test_the_reindex_cap_stops_the_pass(self, collection, monkeypatch):
        """A ceiling is still honoured when one is set explicitly."""
        for index in range(5):
            add_document(collection, f"https://example.com/{index}", content_hash="old")
        stub_fetch(
            monkeypatch,
            FetchResult(
                outcome=Outcome.CHANGED,
                html="<html><body><h1>T</h1><div id='post-body'>brand new words</div></body></html>",
                status_code=200,
            ),
        )
        monkeypatch.setattr(sweep, "_reindex", lambda candidate, text, **_: 2)

        report = sweep.refresh_collection(collection, delay=0, max_reindex=2)

        assert report.reindexed == 2
        # Two, not three: the cap is tested before the next document is
        # fetched, so reaching it costs no extra request.
        assert report.checked == 2
