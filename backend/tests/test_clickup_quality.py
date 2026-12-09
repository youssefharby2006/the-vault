"""The rule-based evidence tier (ingestion guide section 6), 2026-09-22.

The two anchors are the guide's own examples: a comment naming the objects
touched, what changed and what is still open scores high; "the issue solved as
it was all that they didn't change the correct properties" scores low. The
rule is deliberately stingy with `high`. No network, no database.
"""

from __future__ import annotations

import pytest

from clickup import config, quality
from clickup.comments import comment_document
from clickup.model import Comment, Task

from test_clickup_model import task_payload


def comment(text, identifier="c1", author="Tanya"):
    return Comment.parse(
        {"id": identifier, "comment_text": text, "user": {"username": author}, "date": "1787230000000"}
    )


def task(description="Migrate the contacts and set up the lifecycle workflow for the client."):
    return Task.parse(task_payload(markdown_description=description))


STRONG = (
    "All associations were completed for the import file (1,240 contacts). The "
    "majority of issues were on contacts lacking the \"Lifecycle Stage\" property, "
    "so I created a workflow \"Backfill lifecycle\" that sets it from the deal stage "
    "and re-enrolled the affected records. Verified the counts in the "
    "https://app.hubspot.com/contacts/48291034/lists view. Still open: 12 companies "
    "with no domain, listed in missing-domains.csv attached."
)

WEAK = "the issue solved as it was all that they didn't change the correct properties"

PINGS = ["Any updates here?", "Checking now", "Will update tomorrow", "bump"]


class TestTiers:
    def test_the_guides_strong_example_is_high(self):
        evidence = quality.assess(task(), [comment(STRONG)])
        assert evidence.tier == "high"
        assert evidence.specificity >= 2 and evidence.verifiability >= 2 and evidence.outcome >= 1

    def test_the_guides_weak_example_is_low(self):
        evidence = quality.assess(task(), [comment(WEAK)])
        assert evidence.tier == "low"

    def test_coordination_pings_never_rise_on_volume(self):
        comments = [comment(text * 20, identifier=f"c{i}") for i, text in enumerate(PINGS)]
        assert quality.assess(task(), comments).tier == "low"

    def test_a_specific_thread_without_artifacts_is_medium(self):
        text = (
            "Updated the \"Lead Status\" property options and the contacts workflow "
            "so new records enroll on form submission. Tested with 3 test contacts, "
            "all enrolled."
        )
        evidence = quality.assess(task(), [comment(text)])
        assert evidence.tier == "medium"
        assert evidence.verifiability == 0

    def test_a_portal_link_counts_as_the_strongest_artifact(self):
        with_link = quality.assess(
            task(), [comment("Built it, see https://app.hubspot.com/workflows/48291034/view/1")]
        )
        without = quality.assess(task(), [comment("Built it, see the workflow")])
        assert with_link.verifiability > without.verifiability

    def test_tier_rank_orders_the_tiers(self):
        assert quality.tier_rank("low") < quality.tier_rank("medium") < quality.tier_rank("high")


class TestInTheDocument:
    @pytest.fixture(autouse=True)
    def floor(self, monkeypatch):
        monkeypatch.setattr(config, "MIN_COMMENT_CHARS", 0)
        monkeypatch.setattr(config, "MIN_EVIDENCE_TIER", "low")

    def test_the_header_and_metadata_carry_the_tier(self):
        doc = comment_document(task(), [comment(WEAK)])
        assert doc is not None
        assert "Evidence: low" in doc.markdown
        assert "unverified" in doc.markdown
        assert doc.metadata["clickup_evidence_tier"] == "low"
        assert doc.metadata["clickup_sensitivity"] == config.SENSITIVITY

    def test_a_high_thread_carries_no_caveat(self):
        doc = comment_document(task(), [comment(STRONG)])
        assert "Evidence: high" in doc.markdown
        assert "unverified" not in doc.markdown

    def test_the_floor_drops_the_tiers_below_it(self, monkeypatch):
        monkeypatch.setattr(config, "MIN_EVIDENCE_TIER", "medium")
        assert comment_document(task(), [comment(WEAK)]) is None
        assert comment_document(task(), [comment(STRONG)]) is not None

    def test_the_evidence_is_scored_on_human_comments_only(self, monkeypatch):
        monkeypatch.setattr(config, "IGNORED_COMMENT_AUTHORS", frozenset({"clickbot"}))
        bot = comment(STRONG, identifier="b1", author="ClickBot")
        doc = comment_document(task(), [bot, comment(WEAK)])
        assert doc.metadata["clickup_evidence_tier"] == "low"
