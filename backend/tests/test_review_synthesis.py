"""The top of the review: the summary, the verdict and the checklist.

This is the part a person acts on without reading anything underneath it, so
it is the part with the most ways to be quietly wrong. Three of them are
guarded here.

An action item that references a finding which does not exist is a fabricated
task wearing a citation. A readiness verdict that reads better than the
findings underneath it is worse than no verdict at all. And a model that
returns prose where JSON was asked for must not leave the reader with an empty
panel, because the checklist is the feature.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import json
import unittest

from review.model import ReviewFinding, clamp_readiness
from review.parser import ReviewParser
from review.synthesis import derive_synthesis


def finding(
    finding_id: str,
    severity: str = "high",
    category: str = "cost",
    recommendation: str | None = "Add a rate card.",
) -> ReviewFinding:
    return ReviewFinding(
        category=category,
        severity=severity,
        status="issue",
        summary=f"A {severity} problem with {category}.",
        recommendation=recommendation,
        segment_ids=["doc_a:0"],
        finding_id=finding_id,
    )


def synthesis_json(**overrides):
    payload = {
        "executive_summary": "Three sentences about the proposal.",
        "readiness": "needs_edits",
        "readiness_rationale": "The pricing table is incomplete.",
        "action_items": [
            {
                "title": "Complete the pricing structure",
                "priority": "critical",
                "why_it_matters": "The client cannot accept an offer with no price.",
                "what_to_change": "Add a rate card and a total.",
                "finding_ids": ["doc_a#0", "doc_a#1"],
            }
        ],
        "narrative": "The written review.",
    }
    payload.update(overrides)
    return json.dumps(payload)


class ParsingTheSynthesis(unittest.TestCase):
    def setUp(self):
        self.parser = ReviewParser()
        self.findings = [finding("doc_a#0"), finding("doc_a#1", "medium")]

    def test_a_valid_synthesis_is_accepted_whole(self):
        result = self.parser.parse_final_review(synthesis_json(), self.findings)

        self.assertEqual("needs_edits", result.readiness)
        self.assertEqual("model", result.source)
        self.assertEqual(1, len(result.action_items))

        item = result.action_items[0]
        self.assertEqual("Complete the pricing structure", item.title)
        self.assertEqual("critical", item.priority)
        self.assertEqual(["doc_a#0", "doc_a#1"], item.finding_ids)
        # Derived from the references rather than taken from the response,
        # so there is nothing here for a model to get wrong.
        self.assertEqual(["doc_a"], item.document_ids)

    def test_an_invented_finding_reference_is_dropped(self):
        """One hallucinated id costs that link, not the checklist."""
        text = synthesis_json(
            action_items=[
                {
                    "title": "Complete the pricing structure",
                    "priority": "high",
                    "why_it_matters": "why",
                    "what_to_change": "what",
                    "finding_ids": ["doc_a#0", "doc_a#99", "invented"],
                }
            ]
        )

        result = self.parser.parse_final_review(text, self.findings)

        self.assertEqual(["doc_a#0"], result.action_items[0].finding_ids)

    def test_an_item_with_no_surviving_reference_is_dropped(self):
        text = synthesis_json(
            action_items=[
                {
                    "title": "Real task",
                    "priority": "high",
                    "why_it_matters": "why",
                    "what_to_change": "what",
                    "finding_ids": ["doc_a#0"],
                },
                {
                    "title": "Task standing for nothing",
                    "priority": "high",
                    "why_it_matters": "why",
                    "what_to_change": "what",
                    "finding_ids": ["invented"],
                },
            ]
        )

        result = self.parser.parse_final_review(text, self.findings)

        self.assertEqual(1, len(result.action_items))
        self.assertEqual("Real task", result.action_items[0].title)

    def test_a_response_with_nothing_traceable_is_refused(self):
        """Refusing hands the caller the derived checklist, which is better
        than a page of tasks that point nowhere."""
        text = synthesis_json(
            action_items=[
                {
                    "title": "Invented",
                    "priority": "high",
                    "why_it_matters": "why",
                    "what_to_change": "what",
                    "finding_ids": ["nope"],
                }
            ]
        )

        with self.assertRaises(ValueError):
            self.parser.parse_final_review(text, self.findings)

    def test_a_missing_or_invalid_field_is_refused(self):
        cases = {
            "no summary": synthesis_json(executive_summary=""),
            "bad readiness": synthesis_json(readiness="probably fine"),
            "no rationale": synthesis_json(readiness_rationale="   "),
            "bad priority": synthesis_json(
                action_items=[
                    {
                        "title": "t",
                        "priority": "urgent",
                        "why_it_matters": "w",
                        "what_to_change": "c",
                        "finding_ids": ["doc_a#0"],
                    }
                ]
            ),
        }

        for name, text in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.parser.parse_final_review(text, self.findings)

    def test_prose_where_json_was_asked_for_is_refused(self):
        with self.assertRaises(ValueError):
            self.parser.parse_final_review(
                "Here is my review of the documents.", self.findings
            )


class ReadinessCannotOutrankTheFindings(unittest.TestCase):
    """The safeguard. Summarisation drifts optimistic; the counts do not."""

    def test_a_critical_finding_caps_the_verdict_at_not_ready(self):
        findings = [finding("doc_a#0", "critical")]

        self.assertEqual("not_ready", clamp_readiness("ready", findings))
        self.assertEqual("not_ready", clamp_readiness("needs_edits", findings))

    def test_a_high_finding_caps_the_verdict_at_needs_edits(self):
        findings = [finding("doc_a#0", "high")]

        self.assertEqual("needs_edits", clamp_readiness("ready", findings))

    def test_a_more_cautious_verdict_is_left_alone(self):
        """Downgrades only. A careful reviewer over mild findings is allowed."""
        findings = [finding("doc_a#0", "critical")]

        self.assertEqual("blocked", clamp_readiness("blocked", findings))

        mild = [finding("doc_a#0", "low")]
        self.assertEqual("not_ready", clamp_readiness("not_ready", mild))

    def test_an_unrecognised_verdict_falls_to_the_ceiling(self):
        findings = [finding("doc_a#0", "critical")]

        self.assertEqual("not_ready", clamp_readiness("fine", findings))


class TheDerivedChecklist(unittest.TestCase):
    """The fallback. Not a stub: it is what a person sees when the model fails."""

    def test_findings_are_grouped_into_tasks_by_category(self):
        findings = [
            finding("doc_a#0", "critical", "cost"),
            finding("doc_a#1", "medium", "cost"),
            finding("doc_b#0", "high", "scope"),
        ]

        result = derive_synthesis(findings)

        self.assertEqual("derived", result.source)
        self.assertEqual(2, len(result.action_items))

        # Worst group first, so the top of the checklist is where the work is.
        first, second = result.action_items
        self.assertEqual("critical", first.priority)
        self.assertEqual(["doc_a#0", "doc_a#1"], first.finding_ids)
        self.assertEqual("high", second.priority)
        self.assertEqual(["doc_b#0"], second.finding_ids)

    def test_every_finding_reaches_exactly_one_task(self):
        findings = [
            finding(f"doc_a#{index}", "medium", f"cat{index % 3}")
            for index in range(9)
        ]

        result = derive_synthesis(findings)

        covered = [
            finding_id
            for item in result.action_items
            for finding_id in item.finding_ids
        ]

        self.assertEqual(sorted(covered), sorted(f.finding_id for f in findings))
        self.assertEqual(len(covered), len(set(covered)))

    def test_the_verdict_follows_the_severities(self):
        self.assertEqual(
            "not_ready",
            derive_synthesis([finding("doc_a#0", "critical")]).readiness,
        )
        self.assertEqual(
            "needs_edits",
            derive_synthesis([finding("doc_a#0", "high")]).readiness,
        )
        self.assertEqual(
            "ready",
            derive_synthesis([finding("doc_a#0", "low")]).readiness,
        )

    def test_no_recommendation_is_invented_for_a_finding_without_one(self):
        findings = [finding("doc_a#0", "high", "cost", recommendation=None)]

        result = derive_synthesis(findings)

        what = result.action_items[0].what_to_change
        self.assertIn("did not carry a suggested correction", what)

    def test_recommendations_are_reused_and_deduplicated(self):
        findings = [
            finding("doc_a#0", "high", "cost", recommendation="Add a total."),
            finding("doc_a#1", "high", "cost", recommendation="Add a total."),
            finding("doc_a#2", "high", "cost", recommendation="Add a rate."),
        ]

        what = derive_synthesis(findings).action_items[0].what_to_change

        self.assertEqual(1, what.count("Add a total."))
        self.assertIn("Add a rate.", what)

    def test_no_findings_produces_an_honest_empty_result(self):
        result = derive_synthesis([])

        self.assertEqual([], result.action_items)
        self.assertEqual("ready", result.readiness)
        self.assertIn("nothing to act on", result.executive_summary)

    def test_the_narrative_is_carried_through(self):
        result = derive_synthesis(
            [finding("doc_a#0")], narrative="Prose that was not valid JSON."
        )

        self.assertEqual("Prose that was not valid JSON.", result.narrative)


if __name__ == "__main__":
    unittest.main()
