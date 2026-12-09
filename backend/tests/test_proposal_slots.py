"""The slot catalogue and the ledger it is read against.

Two properties are being protected here, and they are the ones the whole
feature rests on.

**The wizard terminates.** Only required core slots gate the plan, derived
slots are capped, and both facts are asserted rather than assumed. If a later
change makes a derived slot blocking, the bound in ADR-002 stops holding and
these tests are where that gets noticed.

**Commitment is not a model's decision.** Whether a client can hold the firm to
a value is read from the catalogue, so nothing upstream can mark a price as
non-binding.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from proposal.ledger import (
    blocking_slots,
    can_export,
    confirm,
    derived_slots,
    for_slot,
    is_plan_ready,
    make_fact,
    recommended_gaps,
    draftable_slots,
    slot_status,
    unconfirmed_assumptions,
    upsert,
    upsert_all,
)
from proposal.model import ProposalState, Slot
from proposal.slots import (
    CORE_SLOTS,
    MAX_DERIVED_PER_CORE,
    MAX_DERIVED_PER_TURN,
    MAX_DERIVED_TOTAL,
    core_slot,
    initial_slots,
    is_commitment,
    is_draftable,
)

REQUIRED = [slot.slot_id for slot in CORE_SLOTS if slot.required]


def state(facts=None, slots=None) -> ProposalState:
    return ProposalState(
        proposal_id="prop_test",
        slots=slots if slots is not None else initial_slots(),
        facts=facts or [],
    )


def answer(state_in: ProposalState, *slot_ids: str) -> ProposalState:
    """Fill the named slots with a from_user fact each."""
    facts = list(state_in.facts)
    for slot_id in slot_ids:
        facts = upsert(facts, make_fact(slot_id, f"value for {slot_id}", "from_user"))
    return replace(state_in, facts=facts)


class TheCatalogue(unittest.TestCase):
    def test_every_slot_is_unique_and_describes_itself(self):
        ids = [slot.slot_id for slot in CORE_SLOTS]

        self.assertEqual(len(ids), len(set(ids)))

        for slot in CORE_SLOTS:
            with self.subTest(slot.slot_id):
                self.assertTrue(slot.label)
                self.assertTrue(slot.question)
                self.assertEqual("core", slot.kind)
                # A core slot belongs to no parent and was prompted by nothing.
                self.assertIsNone(slot.parent)
                self.assertIsNone(slot.prompted_by)

    def test_the_commitments_are_the_ones_a_client_can_enforce(self):
        """Pinned deliberately. Which fields bind the firm is a commercial
        decision, not an implementation detail, so a change here should be a
        change someone made on purpose."""
        self.assertEqual(
            {"scope", "deliverables", "timeline", "pricing", "assumptions",
             "exclusions"},
            {slot.slot_id for slot in CORE_SLOTS if slot.commitment},
        )

    def test_commitment_is_read_from_the_catalogue_not_supplied(self):
        self.assertTrue(is_commitment("pricing"))
        self.assertFalse(is_commitment("objective"))
        # An unknown slot binds nobody.
        self.assertFalse(is_commitment("invented"))

    def test_initial_slots_do_not_share_state_with_the_catalogue(self):
        first = initial_slots()
        first[0] = replace(first[0], override="deferred")

        self.assertIsNone(initial_slots()[0].override)
        self.assertIsNone(CORE_SLOTS[0].override)

    def test_core_slot_lookup(self):
        self.assertEqual("Pricing", core_slot("pricing").label)
        self.assertIsNone(core_slot("nope"))


class SlotStatusIsDerived(unittest.TestCase):
    """Storing `answered` alongside the facts would let the two drift, and the
    failure is a checklist that ticks a slot nothing answers."""

    def test_a_slot_is_answered_when_a_fact_answers_it(self):
        slot = core_slot("client")
        facts = [make_fact("client", "Northwind Traders", "from_user")]

        self.assertEqual("empty", slot_status(slot, []))
        self.assertEqual("answered", slot_status(slot, facts))

    def test_a_decision_overrides_the_derivation(self):
        slot = replace(core_slot("pricing"), override="deferred")

        self.assertEqual("deferred", slot_status(slot, []))
        # Still deferred even once something answers it: the person decided.
        facts = [make_fact("pricing", "Fixed fee", "from_user")]
        self.assertEqual("deferred", slot_status(slot, facts))


class WhatBlocksThePlan(unittest.TestCase):
    def test_an_empty_proposal_blocks_on_every_required_slot(self):
        self.assertEqual(
            set(REQUIRED),
            {slot.slot_id for slot in blocking_slots(state())},
        )
        self.assertFalse(is_plan_ready(state()))

    def test_answering_every_required_slot_opens_the_plan(self):
        self.assertTrue(is_plan_ready(answer(state(), *REQUIRED)))

    def test_deferring_a_required_slot_also_opens_the_plan(self):
        """Pricing is frequently a partner's call. A wizard that cannot be
        moved past it is a wizard people work around."""
        slots = [
            replace(slot, override="deferred")
            if slot.slot_id == "pricing"
            else slot
            for slot in initial_slots()
        ]
        remaining = [s for s in REQUIRED if s != "pricing"]

        self.assertTrue(is_plan_ready(answer(state(slots=slots), *remaining)))

    def test_recommended_slots_are_reported_but_never_block(self):
        ready = answer(state(), *REQUIRED)

        self.assertTrue(is_plan_ready(ready))
        self.assertEqual(
            {"assumptions", "exclusions", "success_criteria"},
            {slot.slot_id for slot in recommended_gaps(ready)},
        )

    def test_a_derived_slot_never_blocks(self):
        """The property the termination bound depends on."""
        slots = [
            *initial_slots(),
            Slot(
                slot_id="scope.historical_data",
                label="Historical deal data",
                kind="derived",
                parent="scope",
                prompted_by="fact_abc123",
                question="Should historical deal data be migrated too?",
            ),
        ]

        ready = answer(state(slots=slots), *REQUIRED)

        self.assertTrue(is_plan_ready(ready))
        self.assertEqual([], blocking_slots(ready))


class TheDerivedBudgets(unittest.TestCase):
    def test_the_caps_are_ordered_so_they_cannot_contradict(self):
        self.assertLessEqual(MAX_DERIVED_PER_TURN, MAX_DERIVED_PER_CORE)
        self.assertLessEqual(MAX_DERIVED_PER_CORE, MAX_DERIVED_TOTAL)

    def test_derived_slots_are_countable_overall_and_per_parent(self):
        slots = [
            *initial_slots(),
            Slot(slot_id="scope.a", label="A", kind="derived", parent="scope"),
            Slot(slot_id="scope.b", label="B", kind="derived", parent="scope"),
            Slot(
                slot_id="timeline.a",
                label="C",
                kind="derived",
                parent="timeline",
            ),
        ]
        current = state(slots=slots)

        self.assertEqual(3, len(derived_slots(current)))
        self.assertEqual(2, len(derived_slots(current, parent="scope")))
        self.assertEqual(1, len(derived_slots(current, parent="timeline")))

    def test_the_wizard_has_an_upper_bound_on_questions(self):
        """The termination argument from ADR-002, as arithmetic.

        Required core slots are a fixed list and derived slots are capped, so
        the number of things the wizard can ever ask is finite and small.
        """
        self.assertLessEqual(len(REQUIRED) + MAX_DERIVED_TOTAL, 20)


class TheLedger(unittest.TestCase):
    def test_a_fact_carries_its_slot_commitment_not_a_supplied_one(self):
        self.assertTrue(make_fact("pricing", "Fixed fee", "from_user").commitment)
        self.assertFalse(make_fact("objective", "Grow", "from_user").commitment)

    def test_the_same_value_twice_updates_rather_than_duplicates(self):
        first = make_fact("timeline", "12 weeks", "model_assumed")
        again = make_fact("timeline", "12  weeks", "from_user")

        # Whitespace-normalised, so the id is about what it says.
        self.assertEqual(first.fact_id, again.fact_id)

        facts = upsert_all([], [first, again])

        self.assertEqual(1, len(facts))
        self.assertEqual("from_user", facts[0].origin)

    def test_a_slot_holds_as_many_facts_as_it_needs(self):
        """A scope is a list, not a sentence."""
        facts = upsert_all(
            [],
            [
                make_fact("scope", "Sales Hub setup", "from_user"),
                make_fact("scope", "Service Hub setup", "from_user"),
            ],
        )

        self.assertEqual(2, len(for_slot(facts, "scope")))

    def test_values_are_whitespace_normalised(self):
        fact = make_fact("client", "  Northwind\n  Traders ", "from_user")

        self.assertEqual("Northwind Traders", fact.value)


class TheExportGate(unittest.TestCase):
    """One thing blocks: a value the model invented that nobody has read.

    Deliberately not narrowed to commitments. Vault can draft a proposed
    solution when the consultant does not have one, and that is the most
    consequential model-supplied value in the document while sitting in a slot
    that is not marked binding.
    """

    def test_an_assumed_commitment_blocks_export(self):
        current = state([make_fact("timeline", "12 weeks", "model_assumed")])

        self.assertFalse(can_export(current))
        self.assertEqual(1, len(unconfirmed_assumptions(current)))

    def test_confirming_it_opens_the_gate(self):
        assumed = make_fact("timeline", "12 weeks", "model_assumed")
        current = state([assumed])

        opened = state(confirm(current.facts, assumed.fact_id))

        self.assertTrue(can_export(opened))

    def test_an_assumed_non_commitment_blocks_too(self):
        """The rule that changed when Vault gained the ability to draft.

        A drafted proposed_solution is not a commitment by the catalogue, and
        under the old narrower gate it would have reached a client unread.
        """
        current = state([
            make_fact("proposed_solution", "Phased migration", "model_assumed")
        ])

        self.assertFalse(can_export(current))
        self.assertEqual(1, len(unconfirmed_assumptions(current)))

    def test_a_commitment_a_person_supplied_does_not_block(self):
        current = state([
            make_fact("pricing", "Fixed fee, 40,000", "from_user"),
            make_fact("timeline", "12 weeks", "from_document"),
        ])

        self.assertTrue(can_export(current))

    def test_confirming_an_unknown_fact_changes_nothing(self):
        assumed = make_fact("pricing", "40,000", "model_assumed")
        current = state([assumed])

        self.assertEqual(current.facts, confirm(current.facts, "fact_missing"))


class WhatVaultMayDraft(unittest.TestCase):
    """The rule: asked, unanswered, and allowed by the catalogue.

    All three, and the middle one is the point. Drafting a scope nobody was
    ever asked about is not assistance, it is the wizard writing the proposal
    and telling the consultant afterwards.
    """

    def asked(self, state_in, *slot_ids):
        return replace(
            state_in,
            slots=[
                replace(slot, asked=True)
                if slot.slot_id in slot_ids
                else slot
                for slot in state_in.slots
            ],
        )

    def test_nothing_is_draftable_before_anything_is_asked(self):
        self.assertEqual([], draftable_slots(state()))

    def test_a_slot_becomes_draftable_once_asked_and_left_empty(self):
        current = self.asked(state(), "proposed_solution", "scope")

        self.assertEqual(
            {"proposed_solution", "scope"},
            {slot.slot_id for slot in draftable_slots(current)},
        )

    def test_answering_it_takes_it_off_the_list(self):
        current = self.asked(state(), "scope")
        answered = answer(current, "scope")

        self.assertEqual([], draftable_slots(answered))

    def test_a_deferred_slot_is_still_draftable(self):
        """"I was asked and I do not have one" is exactly the case this
        exists for, and deferring is how a consultant says it."""
        current = self.asked(state(), "scope")
        deferred = replace(
            current,
            slots=[
                replace(slot, override="deferred")
                if slot.slot_id == "scope"
                else slot
                for slot in current.slots
            ],
        )

        self.assertEqual(
            ["scope"], [slot.slot_id for slot in draftable_slots(deferred)]
        )

    def test_a_dismissed_slot_is_not_draftable(self):
        """The consultant said it does not apply. Drafting it anyway is not
        listening."""
        current = self.asked(state(), "exclusions")
        dismissed = replace(
            current,
            slots=[
                replace(slot, override="dismissed")
                if slot.slot_id == "exclusions"
                else slot
                for slot in current.slots
            ],
        )

        self.assertEqual([], draftable_slots(dismissed))

    def test_the_catalogue_decides_which_slots_can_be_drafted_at_all(self):
        """Asked and empty is not enough on its own."""
        current = self.asked(state(), *[slot.slot_id for slot in CORE_SLOTS])

        self.assertEqual(
            {
                "proposed_solution",
                "scope",
                "deliverables",
                "timeline",
                "pricing",
                "assumptions",
                "exclusions",
                "success_criteria",
            },
            {slot.slot_id for slot in draftable_slots(current)},
        )

    def test_what_vault_can_never_draft(self):
        """Pinned deliberately: these three are refused for a reason rather
        than by omission.

        They are facts about the client. Producing them is not drafting but
        inventing, and no amount of research can check them. Everything else
        is drafted under a gate that ends in a person reading it.
        """
        for slot_id in ("client", "objective", "current_situation"):
            with self.subTest(slot_id):
                self.assertFalse(is_draftable(slot_id))

        self.assertFalse(is_draftable("not_a_slot"))

    def test_a_follow_up_inherits_draftability_from_its_parent(self):
        slots = [
            *initial_slots(),
            Slot(
                slot_id="scope.historical",
                label="Historical data",
                kind="derived",
                parent="scope",
                draftable=True,
                asked=True,
                question="Should closed deals be migrated?",
            ),
        ]

        self.assertIn(
            "scope.historical",
            {slot.slot_id for slot in draftable_slots(state(slots=slots))},
        )


if __name__ == "__main__":
    unittest.main()
