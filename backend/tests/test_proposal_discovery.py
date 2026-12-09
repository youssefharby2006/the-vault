"""One turn of the wizard, and the limits it runs inside.

The interesting tests here are all refusals. A discovery turn is the one place
in the proposal builder where a model is invited to add something that was not
in the plan, so almost everything worth checking is about what happens when it
adds the wrong thing.

Three properties carry the feature and each has tests below:

  **The wizard terminates.** Follow-ups never gate, and they are capped per
  turn, per parent and in total. If any of that stops holding, the bound in
  ADR-002 stops holding with it.

  **A follow-up must be earned.** It names the fact that forced it, and one
  that cannot is dropped. That is what separates a useful clarifying question
  from a generically interesting one.

  **Nothing leaves in the clear, and nothing comes back in placeholders.** The
  ledger holds real names because a person reads it, so every turn substitutes
  on the way out and restores on the way back.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from proposal.discovery import DiscoveryService, askable_slots
from proposal.ledger import for_slot, make_fact, slot_status
from proposal.model import KnownEntity, ProposalState, Slot
from proposal.parser import MAX_QUESTIONS_PER_TURN, DiscoveryParser
from proposal.slots import (
    MAX_DERIVED_PER_CORE,
    MAX_DERIVED_PER_TURN,
    MAX_DERIVED_TOTAL,
    initial_slots,
)
from sanitize.model import Entity
from timing_capture import capture_timing

CLIENT = "Northwind Traders"


def state(facts=None, slots=None, turn=0, entities=None) -> ProposalState:
    return ProposalState(
        proposal_id="prop_test",
        turn=turn,
        slots=slots if slots is not None else initial_slots(),
        facts=facts or [],
        known_entities=entities or [],
    )


def response(facts=(), questions=(), follow_ups=None) -> str:
    payload = {"facts": list(facts), "questions": list(questions)}
    if follow_ups is not None:
        payload["follow_ups"] = list(follow_ups)
    return json.dumps(payload)


def follow_up(slot_id="scope.historical", parent="scope", prompted_by="", **rest):
    return {
        "slot_id": slot_id,
        "label": "Historical data",
        "parent": parent,
        "prompted_by": prompted_by,
        "question": f"Question for {slot_id}?",
        **rest,
    }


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


class WhatMayBeAsked(unittest.TestCase):
    def test_required_slots_come_before_recommended_ones(self):
        order = [slot.slot_id for slot in askable_slots(state())]

        self.assertEqual("client", order[0])
        # A wizard that asks about success criteria before it knows the client
        # feels like it is not listening.
        self.assertGreater(
            order.index("success_criteria"), order.index("pricing")
        )

    def test_an_answered_slot_is_not_asked_about_again(self):
        current = state([make_fact("client", CLIENT, "from_user")])

        self.assertNotIn(
            "client", [slot.slot_id for slot in askable_slots(current)]
        )

    def test_a_deferred_slot_is_not_asked_about_again(self):
        """The consultant decided. Asking again is how a tool loses trust."""
        slots = [
            replace(slot, override="deferred") if slot.slot_id == "pricing" else slot
            for slot in initial_slots()
        ]

        self.assertNotIn(
            "pricing", [slot.slot_id for slot in askable_slots(state(slots=slots))]
        )

    def test_follow_ups_are_asked_before_recommended_slots(self):
        """A follow-up is attached to something just said, so it is topical in
        a way a generic checklist slot is not."""
        slots = [
            *initial_slots(),
            Slot(
                slot_id="scope.historical",
                label="Historical data",
                kind="derived",
                parent="scope",
                question="Should closed deals be migrated?",
            ),
        ]
        order = [slot.slot_id for slot in askable_slots(state(slots=slots))]

        self.assertLess(
            order.index("scope.historical"), order.index("assumptions")
        )


class ParsingATurn(unittest.TestCase):
    def setUp(self):
        self.parser = DiscoveryParser()

    def parse(self, text, current=None, askable=None):
        current = current or state()
        return self.parser.parse(
            text,
            current,
            askable=askable if askable is not None else askable_slots(current),
        )

    def test_a_fact_from_an_answer_cites_the_turn_it_was_said_in(self):
        turn = self.parse(
            response(facts=[{"slot_id": "client", "value": CLIENT}]),
            current=state(turn=3),
        )

        self.assertEqual(1, len(turn.facts))
        self.assertEqual("from_user", turn.facts[0].origin)
        self.assertEqual("turn 4", turn.facts[0].evidence)

    def test_a_fact_for_an_unknown_slot_is_dropped(self):
        turn = self.parse(
            response(facts=[
                {"slot_id": "invented", "value": "x"},
                {"slot_id": "objective", "value": "Grow revenue"},
            ])
        )

        self.assertEqual(["objective"], [f.slot_id for f in turn.facts])
        self.assertEqual(1, turn.dropped["fact_unknown_slot"])

    def test_a_question_about_an_unaskable_slot_is_dropped(self):
        """Answered, deferred or nonexistent. All three read as not listening."""
        current = state([make_fact("client", CLIENT, "from_user")])

        turn = self.parse(
            response(questions=[
                {"slot_id": "client", "question": "Who is the client?"},
                {"slot_id": "objective", "question": "What is the goal?"},
            ]),
            current=current,
        )

        self.assertEqual(["objective"], [q.slot_id for q in turn.questions])
        self.assertEqual(1, turn.dropped["question_unaskable_slot"])

    def test_questions_are_capped_and_deduplicated(self):
        askable = askable_slots(state())
        turn = self.parse(
            response(questions=[
                {"slot_id": slot.slot_id, "question": f"About {slot.slot_id}?"}
                for slot in askable
            ] + [{"slot_id": askable[0].slot_id, "question": "Again?"}])
        )

        self.assertEqual(MAX_QUESTIONS_PER_TURN, len(turn.questions))
        self.assertEqual(
            len(turn.questions), len({q.slot_id for q in turn.questions})
        )

    def test_structural_garbage_raises(self):
        for name, text in {
            "not json": "Here is what I think.",
            "facts not a list": json.dumps({"facts": {}, "questions": []}),
            "questions not a list": json.dumps({"facts": [], "questions": {}}),
        }.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.parse(text)


class FollowUpsAreEarnedAndBounded(unittest.TestCase):
    """The part of the design that could quietly become an agent."""

    def setUp(self):
        self.parser = DiscoveryParser()
        self.fact = make_fact("scope", "Migrate 40 pipelines", "from_user")
        self.current = state([self.fact])

    def parse(self, text, current=None):
        current = current or self.current
        return self.parser.parse(
            text, current, askable=askable_slots(current)
        )

    def test_a_follow_up_citing_a_real_fact_is_accepted(self):
        turn = self.parse(
            response(follow_ups=[follow_up(prompted_by=self.fact.fact_id)])
        )

        self.assertEqual(1, len(turn.follow_ups))
        slot = turn.follow_ups[0]
        self.assertEqual("derived", slot.kind)
        self.assertEqual("scope", slot.parent)
        # Never required. This is the property that bounds the wizard.
        self.assertFalse(slot.required)
        # A follow-up under a commitment slot is itself about a commitment.
        self.assertTrue(slot.commitment)

    def test_a_follow_up_may_cite_a_fact_from_this_very_turn(self):
        """The common case: the answer that just arrived is what earned it."""
        new_fact = make_fact("scope", "Two legacy CRMs", "from_user")

        turn = self.parse(
            response(
                facts=[{"slot_id": "scope", "value": "Two legacy CRMs"}],
                follow_ups=[follow_up(prompted_by=new_fact.fact_id)],
            ),
            current=state(),
        )

        self.assertEqual(1, len(turn.follow_ups))

    def test_a_follow_up_that_cannot_name_its_trigger_is_dropped(self):
        """The rule that stops generically interesting questions."""
        for name, prompted in {
            "missing": "",
            "invented": "fact_doesnotexist",
            "not a string": None,
        }.items():
            with self.subTest(name):
                turn = self.parse(
                    response(follow_ups=[follow_up(prompted_by=prompted)])
                )
                self.assertEqual([], turn.follow_ups)
                self.assertEqual(1, turn.dropped["follow_up_unprompted"])

    def test_a_follow_up_must_hang_off_a_core_slot(self):
        for name, parent in {
            "unknown": "not_a_slot",
            "another derived": "scope.historical",
            "missing": None,
        }.items():
            with self.subTest(name):
                turn = self.parse(
                    response(follow_ups=[
                        follow_up(parent=parent, prompted_by=self.fact.fact_id)
                    ])
                )
                self.assertEqual([], turn.follow_ups)

    def test_a_follow_up_may_not_shadow_an_existing_slot(self):
        turn = self.parse(
            response(follow_ups=[
                follow_up(slot_id="pricing", prompted_by=self.fact.fact_id)
            ])
        )

        self.assertEqual([], turn.follow_ups)
        self.assertEqual(1, turn.dropped["follow_up_duplicate_id"])

    def test_the_same_question_is_not_re_proposed_under_a_new_id(self):
        existing = Slot(
            slot_id="scope.old",
            label="Old",
            kind="derived",
            parent="scope",
            question="Should closed deals be migrated?",
        )
        current = state([self.fact], slots=[*initial_slots(), existing])

        turn = self.parse(
            response(follow_ups=[
                follow_up(
                    slot_id="scope.new",
                    prompted_by=self.fact.fact_id,
                    question="  should closed deals be migrated  ",
                )
            ]),
            current=current,
        )

        self.assertEqual([], turn.follow_ups)
        self.assertEqual(1, turn.dropped["follow_up_already_asked"])

    def test_the_per_turn_budget_holds(self):
        turn = self.parse(
            response(follow_ups=[
                follow_up(slot_id=f"scope.q{index}", prompted_by=self.fact.fact_id)
                for index in range(MAX_DERIVED_PER_TURN + 3)
            ])
        )

        self.assertEqual(MAX_DERIVED_PER_TURN, len(turn.follow_ups))
        self.assertTrue(turn.dropped["follow_up_over_turn_budget"])

    def test_the_per_parent_budget_holds(self):
        existing = [
            Slot(
                slot_id=f"scope.existing{index}",
                label="x",
                kind="derived",
                parent="scope",
                question=f"Existing question {index}?",
            )
            for index in range(MAX_DERIVED_PER_CORE)
        ]
        current = state([self.fact], slots=[*initial_slots(), *existing])

        turn = self.parse(
            response(follow_ups=[
                follow_up(slot_id="scope.another", prompted_by=self.fact.fact_id)
            ]),
            current=current,
        )

        self.assertEqual([], turn.follow_ups)
        self.assertEqual(1, turn.dropped["follow_up_over_parent_budget"])

    def test_the_total_budget_holds(self):
        parents = ["scope", "timeline", "deliverables", "pricing"]
        existing = [
            Slot(
                slot_id=f"{parents[index % len(parents)]}.q{index}",
                label="x",
                kind="derived",
                parent=parents[index % len(parents)],
                question=f"Existing question {index}?",
            )
            for index in range(MAX_DERIVED_TOTAL)
        ]
        current = state([self.fact], slots=[*initial_slots(), *existing])

        turn = self.parse(
            response(follow_ups=[
                follow_up(
                    slot_id="objective.extra",
                    parent="objective",
                    prompted_by=self.fact.fact_id,
                )
            ]),
            current=current,
        )

        self.assertEqual([], turn.follow_ups)
        self.assertEqual(1, turn.dropped["follow_up_over_total_budget"])

    def test_absent_follow_ups_are_fine(self):
        """Proposing none is the correct answer most turns."""
        turn = self.parse(response())

        self.assertEqual([], turn.follow_ups)


class ATurnEndToEnd(unittest.IsolatedAsyncioTestCase):
    def build(self, responses, entities=()):
        client = FakeClaudeClient(responses)
        service = DiscoveryService(
            client=client,
            sanitizer_model_server=FakeLocalModel(),
            detector=StubDetector(entities),
        )
        return service, client

    async def test_a_turn_folds_facts_questions_and_follow_ups_into_the_state(self):
        fact = make_fact("scope", "Migrate 40 pipelines", "from_user")

        service, _ = self.build([
            FakeResponse(
                response(
                    facts=[{"slot_id": "scope", "value": "Migrate 40 pipelines"}],
                    questions=[
                        {"slot_id": "client", "question": "Who is the client?"}
                    ],
                    follow_ups=[follow_up(prompted_by=fact.fact_id)],
                )
            )
        ])

        result = await service.take_turn(state(), "We are migrating 40 pipelines.")

        self.assertEqual(1, result.state.turn)
        self.assertEqual(1, len(for_slot(result.state.facts, "scope")))
        self.assertEqual(
            "answered",
            slot_status(
                next(s for s in result.state.slots if s.slot_id == "scope"),
                result.state.facts,
            ),
        )
        # The follow-up joined the checklist and is waiting to be asked.
        self.assertIn(
            "scope.historical", [s.slot_id for s in result.state.slots]
        )
        self.assertEqual(["client"], [q.slot_id for q in result.questions])
        self.assertEqual(result.questions, result.state.pending_questions)

    async def test_restating_the_same_thing_updates_rather_than_grows(self):
        answer = response(facts=[{"slot_id": "client", "value": CLIENT}])
        service, _ = self.build([FakeResponse(answer), FakeResponse(answer)])

        first = await service.take_turn(state(), CLIENT)
        second = await service.take_turn(first.state, CLIENT)

        self.assertEqual(1, len(for_slot(second.state.facts, "client")))
        self.assertEqual(2, second.state.turn)

    async def test_the_client_name_never_reaches_claude_and_comes_back_intact(self):
        """The invariant, both directions in one test.

        The ledger holds the real name because a person reads it, so the turn
        has to substitute on the way out and restore on the way back.
        """
        service, client = self.build(
            [FakeResponse(
                response(
                    facts=[{"slot_id": "objective", "value": "Help [[CLIENT_1]] consolidate."}],
                    questions=[{"slot_id": "timeline", "question": "When must [[CLIENT_1]] go live?"}],
                )
            )],
            entities=[Entity(text="Northwind", kind="client", source="stub")],
        )

        before = state([make_fact("client", CLIENT, "from_user")])
        result = await service.take_turn(before, "Northwind needs this by March.")

        # Out: nothing in the clear.
        self.assertTrue(client.prompts)
        for prompt in client.prompts:
            self.assertNotIn("Northwind", prompt)
            self.assertIn("[[CLIENT_1]]", prompt)

        # Back: nothing in placeholders.
        objective = for_slot(result.state.facts, "objective")[0]
        self.assertEqual("Help Northwind consolidate.", objective.value)
        self.assertEqual(
            "When must Northwind go live?", result.questions[0].text
        )
        for fact in result.state.facts:
            self.assertNotIn("[[", fact.value)

    async def test_a_known_entity_is_replaced_even_when_detection_misses_it(self):
        """Monotonic confidentiality.

        Detection is a local model. A name it found on turn one must not be
        allowed to leak on turn five because the model had an off day, so the
        decision is carried in the state rather than re-derived.
        """
        service, client = self.build(
            # A detector that finds nothing at all this turn.
            [FakeResponse(response())],
            entities=(),
        )

        carried = state(
            [make_fact("client", CLIENT, "from_user")],
            entities=[KnownEntity(text="Northwind", kind="client")],
        )

        await service.take_turn(carried, "Northwind again.")

        for prompt in client.prompts:
            self.assertNotIn("Northwind", prompt)

    async def test_a_turn_reports_its_timing(self):
        service, _ = self.build([FakeResponse(response())])

        with capture_timing() as captured:
            await service.take_turn(state(), "hello")

        stage = captured.of("stage", stage="discovery")[0]
        self.assertEqual(1, stage["turn"])
        self.assertIn("sanitize_turn", [r["event"] for r in captured.records])

    async def test_a_failed_claude_call_raises_rather_than_inventing(self):
        service, _ = self.build([
            FakeResponse("", success=False, error="Claude exited with code 1"),
        ])

        with self.assertRaises(RuntimeError):
            await service.take_turn(state(), "hello")


if __name__ == "__main__":
    unittest.main()
