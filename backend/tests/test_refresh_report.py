"""The Sunday question: did the weekend pass go well?

A report is only worth running if it stays quiet when things are fine and says
something specific when they are not. These pin both halves, because a check
that always finds something is as useless as one that never does.
"""

from __future__ import annotations

from refresh.report import CollectionReport, _judge


def healthy(**overrides) -> CollectionReport:
    report = CollectionReport(
        collection="hubspot_docs",
        documents=2107,
        checked_in_window=2107,
    )
    for key, value in overrides.items():
        setattr(report, key, value)
    return report


class TestItStaysQuietWhenNothingIsWrong:
    def test_a_clean_pass_raises_nothing(self):
        report = healthy()
        _judge(report, 72)
        assert report.concerns == []
        assert report.healthy

    def test_re_indexing_is_not_itself_a_concern(self):
        """Documents changing is the pipeline working, not a fault."""
        report = healthy(reindexed_in_window=180)
        _judge(report, 72)
        assert report.concerns == []

    def test_a_missing_document_is_not_yet_a_concern(self):
        """One 404 is a counter starting, not a problem. It needs three misses
        across 72 hours before anything happens, and saying so every Sunday
        would train somebody to ignore the report."""
        report = healthy(missing=1)
        _judge(report, 72)
        assert report.concerns == []

    def test_an_empty_collection_says_nothing(self):
        """external_evidence is empty until the fallback gathers something, and
        that is not a fault to report every week."""
        report = CollectionReport(collection="external_evidence", documents=0)
        _judge(report, 72)
        assert report.concerns == []


class TestItSpeaksUpForRealFailures:
    def test_a_sweep_that_never_ran_is_the_loudest_case(self):
        """The failure most likely to go unnoticed: everything looks fine
        because nothing happened."""
        report = healthy(checked_in_window=0)
        _judge(report, 72)
        assert any("did not run" in c for c in report.concerns)

    def test_an_incomplete_pass_says_how_far_behind(self):
        report = healthy(checked_in_window=1600)
        _judge(report, 72)
        assert any("507 document(s) were not reached" in c for c in report.concerns)

    def test_a_partial_reindex_is_flagged_as_impossible(self):
        """The chunks and the inventory row commit together. Disagreement means
        a swap half-landed, which is what replace_file_into_db exists to stop."""
        report = healthy(chunk_mismatches=3)
        _judge(report, 72)
        assert any("should be impossible" in c for c in report.concerns)

    def test_orphan_chunks_are_flagged(self):
        """Retrievable rows with no source to cite, in a product whose whole
        claim is that answers are citable."""
        report = healthy(orphan_chunks=12)
        _judge(report, 72)
        assert any("no inventory row" in c for c in report.concerns)

    def test_failing_documents_are_flagged_as_stale_not_lost(self):
        """Worth saying, but the wording has to make clear nothing was deleted,
        or somebody reads it as data loss."""
        report = healthy(failing=40)
        _judge(report, 72)
        concern = next(c for c in report.concerns if "failing to refresh" in c)
        assert "never delete" in concern

    def test_several_faults_are_all_reported(self):
        report = healthy(checked_in_window=0, chunk_mismatches=1, orphan_chunks=1)
        _judge(report, 72)
        assert len(report.concerns) == 3
        assert not report.healthy
