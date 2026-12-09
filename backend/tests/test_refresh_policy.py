"""The decisions the weekend sweep makes, without a network or a database.

These are the rules from FR-22 to FR-25, and they are all of the form "do not
delete the corpus by accident". They are worth testing in isolation because the
expensive parts around them (fetch, embed) make an end-to-end test slow enough
that nobody runs it, and because every one of these failures is silent: a sweep
that deletes too much still exits zero.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from refresh import config
from refresh.fetch import Outcome, content_digest, normalise_for_digest
from refresh import sweep
from refresh.sweep import Candidate, _ready_to_delete


def candidate(**overrides) -> Candidate:
    base = dict(
        collection="hubspot_docs",
        source_path="https://example.com/a",
        source_url="https://example.com/a",
        content_hash="abc",
        etag='W/"1"',
        last_modified="Wed, 21 Oct 2026 07:28:00 GMT",
        consecutive_missing=0,
        first_missing_at=None,
        title="A page",
        origin="hubspot_docs",
        sensitivity="internal",
        sitemap_lastmod="",
    )
    base.update(overrides)
    return Candidate(**base)


def hours_ago(hours: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


class TestDeletionPolicy:
    """Both conditions, never either. This is FR-25's whole point."""

    def test_one_miss_is_not_enough(self):
        assert not _ready_to_delete(candidate(first_missing_at=hours_ago(200)), 1)

    def test_enough_misses_but_too_recent_is_not_enough(self):
        """Three 404s inside one afternoon is evidence that the afternoon went
        badly, not that the page is gone."""
        assert not _ready_to_delete(candidate(first_missing_at=hours_ago(2)), 3)

    def test_enough_time_but_too_few_misses_is_not_enough(self):
        assert not _ready_to_delete(candidate(first_missing_at=hours_ago(200)), 2)

    def test_both_conditions_met(self):
        assert _ready_to_delete(candidate(first_missing_at=hours_ago(80)), 3)

    def test_a_missing_start_time_never_deletes(self):
        """Belt and braces: without a first_missing_at there is no way to know
        the 72 hours passed, so the answer is no."""
        assert not _ready_to_delete(candidate(first_missing_at=None), 99)

    def test_the_thresholds_are_the_configured_ones(self):
        assert config.MISSING_RUNS_BEFORE_DELETE == 3
        assert config.MISSING_HOURS_BEFORE_DELETE == 72


class TestSchedule:
    """The window. Taken as an argument so this does not wait for Saturday."""

    @pytest.mark.parametrize(
        "moment,expected",
        [
            # The company's weekend is Friday and Saturday.
            (datetime(2026, 9, 5, 12, 0), True),   # Saturday midday
            (datetime(2026, 9, 4, 12, 0), True),   # Friday midday
            (datetime(2026, 9, 6, 12, 0), False),  # Sunday midday, a workday
            (datetime(2026, 9, 1, 12, 0), False),  # Tuesday midday
            # 48 hours, 00:00 Friday to 23:59 Saturday.
            (datetime(2026, 9, 3, 23, 30), False), # Thursday, just before
            (datetime(2026, 9, 4, 0, 0), True),    # exactly at the start
            (datetime(2026, 9, 5, 0, 30), True),   # Saturday, just after midnight
            (datetime(2026, 9, 5, 23, 59), True),  # the last minute
            (datetime(2026, 9, 6, 0, 0), False),   # exactly at the end
        ],
    )
    def test_window(self, moment, expected):
        assert config.window_is_open(moment) is expected

    @pytest.mark.parametrize(
        "moment",
        [datetime(2026, 9, 4, 0, 0), datetime(2026, 9, 4, 15, 0), datetime(2026, 9, 5, 22, 0)],
    )
    def test_a_pass_runs_until_sunday_midnight_whenever_it_starts(self, moment):
        """One 48-hour window: a pass started on Friday is not cut off at
        Friday midnight, and an end hour of 24 does not crash."""
        assert config.window_closes_at(moment) == datetime(2026, 9, 6, 0, 0)

    def test_a_window_that_stops_before_midnight_still_closes_that_day(self, monkeypatch):
        monkeypatch.setattr(config, "START_HOUR", 1)
        monkeypatch.setattr(config, "END_HOUR", 23)
        assert config.window_closes_at(datetime(2026, 9, 4, 12, 0)) == datetime(2026, 9, 4, 23, 0)

    def test_the_window_is_shut_outside_its_days(self):
        assert config.window_closes_at(datetime(2026, 9, 6, 12, 0)) is None

    def test_a_weekday_never_opens_whatever_the_hour(self):
        assert not any(
            config.window_is_open(datetime(2026, 9, 2, hour, 0)) for hour in range(24)
        )


class TestContentDigest:
    """The hash is what decides a re-index, so what it ignores matters."""

    def test_identical_text_hashes_the_same(self):
        assert content_digest("hello world") == content_digest("hello world")

    def test_surrounding_whitespace_is_not_a_change(self):
        """A trailing newline appearing or vanishing between fetches must not
        cost a full re-embed of the document."""
        assert content_digest("hello") == content_digest("  hello\n\n")

    def test_real_changes_are_seen(self):
        assert content_digest("hello world") != content_digest("hello worlds")

    def test_a_no_break_space_is_not_a_change(self):
        """The case that made this necessary.

        knowledge.hubspot.com serves the same sentence with either U+0020 or
        U+00A0 in the same position depending on which render answers. Half the
        chunks in the corpus contain at least one, so hashing them apart meant
        re-embedding most of the corpus every weekend to store the same text.
        """
        assert content_digest("Account \u00a0Billing".replace(" \u00a0", "\u00a0")) == (
            content_digest("Account\u0020Billing")
        )

    def test_other_space_separators_are_not_a_change(self):
        """Not only NBSP. Anything Unicode calls a space separator."""
        for space in ("\u2007", "\u2009", "\u202f", "\u3000"):
            assert content_digest(f"a{space}b") == content_digest("a b"), space

    def test_zero_width_characters_are_not_a_change(self):
        """Invisible in both directions: they move the hash and nobody can see
        them."""
        assert content_digest("Bill\u200bing") == content_digest("Billing")

    def test_normalisation_does_not_touch_visible_text(self):
        """The digest normalises; what gets indexed and cited does not."""
        assert normalise_for_digest("the\u00a0quick brown fox") == "the quick brown fox"


class TestSourceAwareCleaning:
    """Two hosts, two fetch shapes, two cleaners.

    313 documents came from developers.hubspot.com as markdown source; 1,784
    came from knowledge.hubspot.com as HTML. Refreshing either through the
    other's path rewrites it into a different shape than it was indexed in, and
    the corpus drifts apart one weekend at a time. This was got wrong once
    already, which is why it is pinned.
    """

    def test_developer_docs_are_fetched_as_markdown(self):
        url = "https://developers.hubspot.com/docs/apps/some-page"
        target, is_markdown = sweep.fetch_target(url)
        assert target == url + ".md"
        assert is_markdown

    def test_knowledge_base_pages_are_fetched_as_html(self):
        """knowledge.hubspot.com answers 404 for .md, so asking would break it."""
        url = "https://knowledge.hubspot.com/crm-setup/create-companies"
        target, is_markdown = sweep.fetch_target(url)
        assert target == url
        assert not is_markdown

    def test_a_url_already_ending_in_md_is_not_doubled(self):
        url = "https://developers.hubspot.com/docs/apps/some-page.md"
        target, is_markdown = sweep.fetch_target(url)
        assert target == url
        assert is_markdown

    def test_served_markdown_loses_its_llms_banner_and_front_matter(self):
        """The two things developers.hubspot.com puts above every page."""
        raw = (
            "> ## Documentation Index\n"
            "> Fetch the complete documentation index at: https://x/llms.txt\n"
            "> Use this file to discover all available pages before exploring further.\n"
            "\n"
            "---\n"
            "id: 344efd67-ec9d-4a7b-8483-8c3be2e14c99\n"
            "---\n"
            "\n"
            "# Add telemetry\n"
            "\n"
            "> Learn how to set up telemetry.\n"
        )
        out = sweep._to_markdown(raw, "https://developers.hubspot.com/x", is_markdown=True)

        assert out is not None
        assert out.startswith("# Add telemetry")
        assert "Documentation Index" not in out
        assert "344efd67" not in out

    def test_served_markdown_loses_mdx_imports_and_components(self):
        raw = (
            "import Foo from './Foo';\n"
            "\n"
            "# Real heading\n"
            "\n"
            "<ComponentProp name='x' />\n"
            "\n"
            "Real body text.\n"
        )
        out = sweep._to_markdown(raw, "https://developers.hubspot.com/x", is_markdown=True)

        assert out is not None
        assert "import Foo" not in out
        assert "ComponentProp" not in out
        assert "Real body text." in out

    def test_knowledge_base_html_uses_hubspots_own_selector(self):
        """The other 1,784. Extraction keys off HubSpot's #post-body, because
        that is what the corpus was built from: the generic extractor produced
        83% of one article and a document 393 characters shorter."""
        html = (
            "<html><body>"
            "<nav>Site navigation</nav>"
            "<h1>Real heading</h1>"
            "<div id='post-body'>"
            "<p>Real body text here.</p>"
            "<div class='blog-post-topic-wrapper'>Topic chip</div>"
            "</div>"
            "<footer>Site footer</footer>"
            "</body></html>"
        )
        out = sweep._to_markdown(html, "https://knowledge.hubspot.com/x", is_markdown=False)

        assert out is not None
        assert "Real body text here." in out
        assert out.startswith("# Real heading")
        # Chrome outside #post-body never reaches the index.
        assert "Site navigation" not in out
        assert "Site footer" not in out
        # The topic chip is metadata, not a line of chunk text.
        assert "Topic chip" not in out

    def test_external_evidence_uses_its_own_pipeline(self):
        """The deep-search fallback ingests arbitrary pages, which have no
        #post-body and no shape in common. Sending them through the HubSpot
        extractor produces nothing at all."""
        html = (
            "<html><body><article>"
            "<h1>Some third-party page</h1>"
            "<p>Body text from anywhere on the web.</p>"
            "</article></body></html>"
        )

        external = sweep._to_markdown(
            html, "https://example.com/a", is_markdown=False, origin="external_evidence"
        )
        hubspot = sweep._to_markdown(
            html, "https://example.com/a", is_markdown=False, origin="hubspot_docs"
        )

        assert external is not None
        assert "Body text from anywhere on the web." in external
        # The same page through the HubSpot path finds no article body.
        assert hubspot is None

    def test_a_page_with_no_article_body_is_refused(self):
        """A listing page has no #post-body. Returning None is what stops a
        real document being replaced with nothing."""
        html = "<html><body><nav>Links</nav><p>Not an article</p></body></html>"
        assert sweep._to_markdown(html, "https://knowledge.hubspot.com/x", is_markdown=False) is None

    def test_knowledge_base_links_are_made_absolute(self):
        """A citation resolving to /account-management/manage-seats resolves to
        nothing."""
        html = (
            "<html><body><h1>T</h1><div id='post-body'>"
            "<p>See <a href='/account-management/manage-seats'>seats</a>.</p>"
            "</div></body></html>"
        )
        out = sweep._to_markdown(
            html, "https://knowledge.hubspot.com/crm/x", is_markdown=False
        )
        assert out is not None
        assert "https://knowledge.hubspot.com/account-management/manage-seats" in out


class TestOutcomes:
    def test_an_outage_is_not_a_deletion(self):
        """The distinction the whole failure policy rests on: FAILED and
        MISSING are different outcomes and only one of them can ever remove
        anything."""
        assert Outcome.FAILED is not Outcome.MISSING
        assert {o.value for o in Outcome} == {
            "unchanged",
            "changed",
            "missing",
            "failed",
        }


class TestPassSummary:
    """The summary line is the whole record of a pass: it is what gets printed
    and what gets kept. Anything it leaves out did not happen, as far as the
    person reading the log on Monday is concerned."""

    def test_a_clean_pass_says_only_what_it_did(self):
        report = sweep.Report(collection="c", checked=10, unchanged=10)
        line = report.summary()
        assert "checked 10, unchanged 10" in line
        assert "held by another run" not in line
        assert "stopped early" not in line

    def test_documents_held_by_another_run_are_named(self):
        """A pass blocked entirely by a stale lock touches nothing. Without
        this it reports the same all-zero line as a pass with no work to do,
        and the two mean opposite things."""
        report = sweep.Report(collection="c", skipped_locked=7)
        assert "skipped 7 held by another run" in report.summary()

    def test_the_lock_count_survives_alongside_the_other_notes(self):
        report = sweep.Report(
            collection="c",
            skipped_locked=2,
            skipped_by_lastmod=5,
            stopped_early="window closed",
        )
        line = report.summary()
        assert "5 answered by the sitemap" in line
        assert "skipped 2 held by another run" in line
        assert "stopped early: window closed" in line
