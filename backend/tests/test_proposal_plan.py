"""The checks and the plan: the last cheap moment to notice this is wrong.

Fixing a wrong scope on the plan screen costs a sentence. Fixing it after
thirteen sections have been generated costs the generation. So the tests here
are mostly about the plan telling the truth rather than reading well.

The one that matters most is provenance. A plan that shows values without
saying where they came from reads as agreed, and half of them may be a model's
proposal nobody has looked at.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from proposal.checks import (
    ContradictionCheck,
    missing_risks,
    unconfirmed_risk,
)
from proposal.ledger import confirm, make_fact
from proposal.model import ProposalState
from proposal.plan import build
from proposal.slots import initial_slots

CLIENT = "Northwind Traders"


def state(facts=None, slots=None) -> ProposalState:
    return ProposalState(
        proposal_id="prop_test",
        turn=4,
        slots=slots if slots is not None else initial_slots(),
        facts=facts or [],
    )


def filled(*slot_ids, origin="from_user") -> list:
    return [
        make_fact(slot_id, f"Something about {slot_id}.", origin)
        for slot_id in slot_ids
    ]


class FakeClaudeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def run(self, request):
        self.prompts.append(request.prompt)
        return self.responses.pop(0)

    def stream(self, request):
        yield ""


class FakeResponse:
    def __init__(self, text, success=True, error=None):
        self.text = text
        self.success = success
        self.error = error
        self.structured_data = None
        self.duration_seconds = 0.0


class TheChecklist(unittest.TestCase):
    """No model, no network. A checklist cannot have an off day and cannot be
    talked out of an item."""

    def test_an_empty_proposal_is_missing_everything_it_should_have(self):
        kinds = {risk.kind for risk in missing_risks(state())}

        self.assertIn("omission", kinds)
        self.assertIn("support_period", kinds)
        self.assertIn("change_control", kinds)
        self.assertIn("data_ownership", kinds)

    def test_answering_a_slot_clears_its_omission(self):
        before = {
            tuple(risk.slot_ids) for risk in missing_risks(state())
        }
        after = {
            tuple(risk.slot_ids)
            for risk in missing_risks(state(filled("exclusions")))
        }

        self.assertIn(("exclusions",), before)
        self.assertNotIn(("exclusions",), after)

    def test_dismissing_a_slot_clears_it_too(self):
        """The consultant considered it and said no. Reporting it again is not
        diligence, it is nagging."""
        slots = [
            replace(slot, override="dismissed")
            if slot.slot_id == "success_criteria"
            else slot
            for slot in initial_slots()
        ]

        omissions = {
            tuple(risk.slot_ids)
            for risk in missing_risks(state(slots=slots))
            if risk.kind == "omission"
        }

        self.assertNotIn(("success_criteria",), omissions)

    def test_a_topic_mentioned_anywhere_in_the_ledger_is_not_reported(self):
        facts = [
            make_fact(
                "assumptions",
                "Includes a 30-day hypercare support window after go-live.",
                "from_user",
            )
        ]

        kinds = {risk.kind for risk in missing_risks(state(facts))}

        self.assertNotIn("support_period", kinds)

    def test_every_risk_says_what_the_omission_costs(self):
        for risk in missing_risks(state()):
            with self.subTest(risk.kind):
                self.assertTrue(risk.summary)
                self.assertTrue(risk.suggestion)
                self.assertIn(risk.severity, {"high", "medium", "low"})


class TheUnreadRisk(unittest.TestCase):
    def test_nothing_drafted_means_no_risk(self):
        self.assertIsNone(unconfirmed_risk(state(filled("scope"))))

    def test_a_drafted_value_is_reported_until_it_is_read(self):
        drafted = filled("scope", origin="model_assumed")
        current = state(drafted)

        risk = unconfirmed_risk(current)
        self.assertIsNotNone(risk)
        self.assertEqual("high", risk.severity)
        self.assertEqual([drafted[0].fact_id], risk.fact_ids)

        read = state(confirm(drafted, drafted[0].fact_id))
        self.assertIsNone(unconfirmed_risk(read))


class Contradictions(unittest.IsolatedAsyncioTestCase):
    """One rule: a contradiction names both sides, or it is an opinion."""

    def setUp(self):
        self.facts = filled("timeline", "scope")
        self.state = state(self.facts)

    def response(self, *entries):
        return FakeResponse(json.dumps({"contradictions": list(entries)}))

    async def run_check(self, *responses):
        client = FakeClaudeClient(list(responses))
        return await ContradictionCheck(client).run(self.state), client

    async def test_a_traceable_contradiction_is_kept(self):
        risks, _ = await self.run_check(self.response({
            "summary": "The timeline does not contain the scope.",
            "severity": "high",
            "suggestion": "Extend it or phase the work.",
            "fact_ids": [self.facts[0].fact_id, self.facts[1].fact_id],
        }))

        self.assertEqual(1, len(risks))
        self.assertEqual("contradiction", risks[0].kind)
        self.assertEqual({"timeline", "scope"}, set(risks[0].slot_ids))

    async def test_one_side_is_not_a_contradiction(self):
        risks, _ = await self.run_check(self.response({
            "summary": "The timeline feels short.",
            "severity": "high",
            "fact_ids": [self.facts[0].fact_id],
        }))

        self.assertEqual([], risks)

    async def test_an_invented_fact_id_is_dropped(self):
        risks, _ = await self.run_check(self.response({
            "summary": "Something disagrees.",
            "fact_ids": [self.facts[0].fact_id, "fact_invented00"],
        }))

        self.assertEqual([], risks)

    async def test_nothing_found_is_the_common_answer(self):
        risks, _ = await self.run_check(self.response())

        self.assertEqual([], risks)

    async def test_a_ledger_too_small_to_disagree_costs_no_call(self):
        client = FakeClaudeClient([])
        risks = await ContradictionCheck(client).run(state(filled("scope")))

        self.assertEqual([], risks)
        self.assertEqual([], client.prompts)


class ThePlan(unittest.TestCase):
    def test_an_answered_slot_appears_with_its_facts(self):
        plan = build(state(filled("client", "scope")))

        self.assertEqual(
            {"client", "scope"}, {entry.slot_id for entry in plan.entries}
        )
        self.assertEqual(1, len(plan.entries[0].facts))

    def test_an_empty_slot_is_reported_as_a_gap_rather_than_an_empty_row(self):
        plan = build(state(filled("client")))

        self.assertNotIn(
            "timeline", {entry.slot_id for entry in plan.entries}
        )
        self.assertIn("timeline", plan.blocking)

    def test_a_slot_whose_every_value_is_unread_is_marked(self):
        """"Timeline: 12 weeks" and "Timeline: 12 weeks, which we suggested
        and you have not read" are different sentences."""
        plan = build(state(filled("timeline", origin="model_assumed")))

        entry = next(e for e in plan.entries if e.slot_id == "timeline")
        self.assertTrue(entry.all_unread)
        self.assertFalse(plan.exportable)

    def test_confirming_it_clears_the_mark_and_opens_the_export(self):
        drafted = filled("timeline", origin="model_assumed")
        read = state(confirm(drafted, drafted[0].fact_id))

        plan = build(read)
        entry = next(e for e in plan.entries if e.slot_id == "timeline")

        self.assertFalse(entry.all_unread)
        self.assertTrue(plan.exportable)
        self.assertEqual([], plan.unread)

    def test_risks_come_worst_first_and_traceable_first(self):
        from proposal.checks import Risk

        plan = build(
            state(),
            [
                Risk(kind="a", severity="low", summary="c", suggestion=""),
                Risk(kind="b", severity="high", summary="b", suggestion=""),
                Risk(
                    kind="c",
                    severity="high",
                    summary="a",
                    suggestion="",
                    fact_ids=["fact_1"],
                ),
            ],
        )

        self.assertEqual(["a", "b", "c"], [risk.summary for risk in plan.risks])

    def test_the_plan_reports_readiness_and_exportability_separately(self):
        """They are different questions. Everything answered is not the same
        as everything read."""
        required = [
            slot.slot_id for slot in initial_slots() if slot.required
        ]
        drafted = state(filled(*required, origin="model_assumed"))

        plan = build(drafted)

        self.assertTrue(plan.ready)
        self.assertFalse(plan.exportable)
        self.assertEqual(len(required), len(plan.unread))


if __name__ == "__main__":
    unittest.main()
