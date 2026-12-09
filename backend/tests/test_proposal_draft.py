"""Vault proposing an answer, and the checking that makes it safe.

This is the one stage where a model originates content rather than
reorganising it, so the tests are almost entirely about the machinery that
constrains it:

  the gate      only a slot that is draftable, was asked, and is unanswered
  the checking  a statement resting on contradicted evidence is dropped
  the honesty   a claim nothing settles is kept and marked, never asserted
  the refusal   when nothing survives, the slot stays open and says why
  the gate again  everything it produces is model_assumed, so it cannot leave
                  until a person has read it

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from LLM.model import Evidence
from proposal.draft import MAX_DRAFT_CLAIMS, DraftService, NotDraftable
from proposal.ledger import can_export, for_slot, make_fact
from proposal.model import KnownEntity, ProposalState
from proposal.slots import initial_slots
from review.research.service import ResearchResult
from sanitize.model import Entity
from timing_capture import capture_timing

CLIENT = "Northwind Traders"


def state(facts=None, asked=(), entities=None) -> ProposalState:
    return ProposalState(
        proposal_id="prop_test",
        turn=2,
        slots=[
            replace(slot, asked=True) if slot.slot_id in asked else slot
            for slot in initial_slots()
        ],
        facts=facts or [],
        known_entities=entities or [],
    )


def draft_response(statements, claims):
    return json.dumps({"statements": statements, "claims": claims})


def verdicts(*pairs):
    return json.dumps({
        "verdicts": [
            {"claim": claim, "verdict": verdict} for claim, verdict in pairs
        ]
    })


class FakeClaudeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.task_types: list[str] = []

    async def run(self, request):
        self.prompts.append(request.prompt)
        self.task_types.append(request.task_type)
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


class FakeResearch:
    """Returns scripted evidence per research query."""

    def __init__(self, evidence_for=None):
        self.evidence_for = evidence_for or {}
        self.queries: list[str | None] = []

    async def research(self, need):
        self.queries.append(need.research_query)
        return ResearchResult(
            need=need,
            evidence=self.evidence_for.get(need.question, []),
            searched_externally=need.research_query is not None,
        )


class StubDetector:
    def __init__(self, entities=()):
        self._entities = list(entities)

    def detect(self, text):
        return [entity for entity in self._entities if entity.text in text]


class FakeLocalModel:
    def generate(self, request):
        from LLM.model import GenerationResponse

        return GenerationResponse(
            text='{"entities": []}',
            model="fake-local",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    def stream(self, request):
        yield ""

    def health(self):
        return True


def evidence(text="HubSpot custom objects require Professional."):
    return Evidence(
        source="internal",
        title="HubSpot pricing by tier",
        url="https://developers.hubspot.com/tiers",
        text=text,
    )


def build(responses, research=None, entities=()):
    client = FakeClaudeClient(responses)
    service = DraftService(
        client=client,
        sanitizer_model_server=FakeLocalModel(),
        research_service=research or FakeResearch(),
        detector=StubDetector(entities),
    )
    return service, client


class TheGate(unittest.IsolatedAsyncioTestCase):
    """Checked here, not trusted from the caller, and each refusal explains
    itself: "you cannot draft that" is unhelpful when the reason is "nobody has
    been asked yet"."""

    async def test_a_slot_nobody_was_asked_about_is_refused(self):
        service, client = build([])

        with self.assertRaises(NotDraftable) as caught:
            await service.draft(state(), "scope")

        self.assertIn("not been asked", str(caught.exception))
        # And it cost no model call.
        self.assertEqual([], client.prompts)

    async def test_a_slot_vault_can_never_draft_is_refused(self):
        service, _ = build([])

        with self.assertRaises(NotDraftable) as caught:
            await service.draft(state(asked=("client",)), "client")

        self.assertIn("only you can answer", str(caught.exception))

    async def test_an_answered_slot_is_refused(self):
        service, _ = build([])
        current = state(
            [make_fact("scope", "Two hubs", "from_user")], asked=("scope",)
        )

        with self.assertRaises(NotDraftable) as caught:
            await service.draft(current, "scope")

        self.assertIn("already has an answer", str(caught.exception))

    async def test_an_unknown_slot_is_refused(self):
        service, _ = build([])

        with self.assertRaises(NotDraftable):
            await service.draft(state(), "invented_slot")


class DraftingAndChecking(unittest.IsolatedAsyncioTestCase):
    async def test_a_supported_statement_lands_as_an_unread_assumption(self):
        claim = "The HubSpot import API supports staged deal migration."

        service, client = build(
            [
                FakeResponse(draft_response(
                    [{"statement": "Migrate open deals only.", "rests_on": [claim]}],
                    [{"claim": claim, "query": "hubspot staged deal import"}],
                )),
                FakeResponse(verdicts((claim, "supported"))),
            ],
            research=FakeResearch({claim: [evidence()]}),
        )

        new_state, result = await service.draft(
            state(asked=("scope",)), "scope"
        )

        self.assertIsNone(result.refused)
        self.assertEqual(1, len(result.facts))

        landed = for_slot(new_state.facts, "scope")[0]
        self.assertEqual("Migrate open deals only.", landed.value)
        # The whole point of the gate: a drafted value cannot leave unread.
        self.assertEqual("model_assumed", landed.origin)
        self.assertTrue(landed.needs_confirmation)
        self.assertFalse(can_export(new_state))
        # And it says where its support came from. The "who" is already in
        # `origin`, so the citation carries only the "where".
        self.assertEqual("from HubSpot pricing by tier", landed.evidence)

        self.assertEqual(
            ["proposal_draft", "proposal_reconcile"], client.task_types
        )

    async def test_a_contradicted_statement_is_dropped(self):
        """The whole reason for having looked."""
        good = "Sales Hub supports custom pipelines."
        bad = "Sales Hub Starter supports custom objects."

        service, _ = build(
            [
                FakeResponse(draft_response(
                    [
                        {"statement": "Configure custom pipelines.", "rests_on": [good]},
                        {"statement": "Model subscriptions as custom objects.", "rests_on": [bad]},
                    ],
                    [
                        {"claim": good, "query": "sales hub custom pipelines"},
                        {"claim": bad, "query": "sales hub starter custom objects"},
                    ],
                )),
                FakeResponse(verdicts((good, "supported"), (bad, "contradicted"))),
            ],
            research=FakeResearch({good: [evidence()], bad: [evidence()]}),
        )

        _, result = await service.draft(state(asked=("scope",)), "scope")

        self.assertEqual(
            ["Configure custom pipelines."],
            [fact.value for fact in result.facts],
        )

    async def test_an_unsettled_claim_is_kept_and_marked(self):
        """"We think this is true and could not confirm it" is honest and
        useful. Silently asserting it is neither."""
        claim = "The legacy CRM exposes a bulk export."

        service, _ = build(
            [
                FakeResponse(draft_response(
                    [{"statement": "Export in bulk from the legacy CRM.", "rests_on": [claim]}],
                    [{"claim": claim, "query": "legacy crm bulk export"}],
                )),
                FakeResponse(verdicts((claim, "unsettled"))),
            ],
            research=FakeResearch({claim: [evidence()]}),
        )

        _, result = await service.draft(state(asked=("scope",)), "scope")

        self.assertEqual(1, len(result.facts))
        self.assertEqual([claim], result.unsettled)

    async def test_a_claim_with_no_evidence_is_unsettled_without_asking(self):
        """Ruling on an empty evidence set is ruling from memory, which is the
        failure this stage exists to avoid."""
        claim = "Nothing was found about this."

        service, client = build(
            [
                FakeResponse(draft_response(
                    [{"statement": "Do the thing.", "rests_on": [claim]}],
                    [{"claim": claim, "query": "something"}],
                )),
            ],
            research=FakeResearch({}),
        )

        _, result = await service.draft(state(asked=("scope",)), "scope")

        # Only the drafting call. No reconcile, because there was nothing to
        # reconcile against.
        self.assertEqual(["proposal_draft"], client.task_types)
        self.assertEqual([claim], result.unsettled)
        self.assertEqual(1, len(result.facts))

    async def test_a_statement_resting_on_nothing_is_fine(self):
        """"We propose two training sessions" rests on no checkable fact and
        is a legitimate proposal."""
        service, client = build([
            FakeResponse(draft_response(
                [{"statement": "Run two training sessions.", "rests_on": []}],
                [],
            )),
        ])

        _, result = await service.draft(
            state(asked=("deliverables",)), "deliverables"
        )

        self.assertEqual(1, len(result.facts))
        self.assertEqual(["proposal_draft"], client.task_types)

    async def test_everything_contradicted_refuses_and_changes_nothing(self):
        claim = "This is not so."
        before = state(asked=("timeline",))

        service, _ = build(
            [
                FakeResponse(draft_response(
                    [{"statement": "Eight weeks.", "rests_on": [claim]}],
                    [{"claim": claim, "query": "how long"}],
                )),
                FakeResponse(verdicts((claim, "contradicted"))),
            ],
            research=FakeResearch({claim: [evidence()]}),
        )

        after, result = await service.draft(before, "timeline")

        self.assertIsNotNone(result.refused)
        self.assertEqual([], result.facts)
        # The slot stays open and the ledger is untouched.
        self.assertEqual(before.facts, after.facts)
        self.assertEqual([], for_slot(after.facts, "timeline"))

    async def test_the_research_budget_holds(self):
        claims = [
            {"claim": f"Claim number {index}.", "query": f"query {index}"}
            for index in range(MAX_DRAFT_CLAIMS + 4)
        ]
        research = FakeResearch({})

        service, _ = build(
            [FakeResponse(draft_response(
                [{"statement": "Do it.", "rests_on": []}], claims
            ))],
            research=research,
        )

        _, result = await service.draft(state(asked=("scope",)), "scope")

        self.assertEqual(MAX_DRAFT_CLAIMS, len(result.claims))
        self.assertEqual(MAX_DRAFT_CLAIMS, len(research.queries))

    async def test_a_query_naming_an_entity_is_stripped_not_sent(self):
        """external_gate would refuse it downstream. Dropping the query here
        leaves the claim checkable internally and honestly unsettled after."""
        claim = "The client runs three CRMs."
        research = FakeResearch({})

        service, _ = build(
            [FakeResponse(draft_response(
                [{"statement": "Consolidate them.", "rests_on": [claim]}],
                [{"claim": claim, "query": "how many CRMs does [[CLIENT_1]] run"}],
            ))],
            research=research,
        )

        await service.draft(state(asked=("scope",)), "scope")

        self.assertEqual([None], research.queries)


class NothingLeavesInTheClear(unittest.IsolatedAsyncioTestCase):
    async def test_the_ledger_is_pseudonymised_and_the_draft_comes_back_intact(self):
        service, client = build(
            [
                FakeResponse(draft_response(
                    [{"statement": "Migrate [[CLIENT_1]] onto one CRM.", "rests_on": []}],
                    [],
                )),
            ],
            entities=[Entity(text="Northwind", kind="client", source="stub")],
        )

        before = state(
            [make_fact("client", CLIENT, "from_user")],
            asked=("scope",),
            entities=[KnownEntity(text="Northwind", kind="client")],
        )

        after, result = await service.draft(before, "scope")

        for prompt in client.prompts:
            self.assertNotIn("Northwind", prompt)

        self.assertEqual(
            "Migrate Northwind onto one CRM.", result.facts[0].value
        )
        for fact in after.facts:
            self.assertNotIn("[[", fact.value)

    async def test_the_stage_reports_its_timing(self):
        service, _ = build([
            FakeResponse(draft_response(
                [{"statement": "Do it.", "rests_on": []}], []
            )),
        ])

        with capture_timing() as captured:
            await service.draft(state(asked=("scope",)), "scope")

        line = captured.of("stage", stage="draft")[0]
        self.assertEqual("scope", line["slot_id"])
        self.assertEqual(1, line["kept"])
        self.assertEqual("ok", line["status"])


if __name__ == "__main__":
    unittest.main()
