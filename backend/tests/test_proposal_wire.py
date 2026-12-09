"""The proposal state as it crosses the wire.

The server holds nothing between turns, so what arrives on turn five is
whatever the browser chose to send. That makes this module a trust boundary,
not a serializer, and every test here is about something a client could claim
that the server must not believe.

The two that matter most:

  A client that flips `commitment: false` on the pricing fact would walk
  straight through the export gate.

  A client that marks a follow-up `required: true` would re-open the
  termination bound the whole design rests on.

Both are recomputed on the way in rather than read.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from proposal.ledger import draftable_slots, for_slot, make_fact, slot_status
from proposal.model import BriefRef, KnownEntity, ProposalState, Question, Slot
from proposal.slots import CORE_SLOTS, MAX_DERIVED_TOTAL, initial_slots
from proposal.wire import state_from_dict, state_to_dict
from review.model import DocumentFailure

CLIENT = "Northwind Traders"


def full_state() -> ProposalState:
    return ProposalState(
        proposal_id="prop_test000001",
        turn=3,
        slots=[
            *initial_slots(),
            Slot(
                slot_id="scope.historical",
                label="Historical data",
                kind="derived",
                commitment=True,
                question="Should closed deals be migrated?",
                parent="scope",
                prompted_by="fact_abc123456789",
            ),
        ],
        facts=[
            make_fact("client", CLIENT, "from_user", evidence="turn 1"),
            make_fact("pricing", "Fixed fee", "model_assumed"),
        ],
        brief=[
            BriefRef(
                document_id="doc_abc",
                name="RFP.pdf",
                file_type="pdf",
                segments=12,
                facts_found=4,
            )
        ],
        failures=[
            DocumentFailure(name="broken.pdf", stage="parse", error="unreadable")
        ],
        known_entities=[KnownEntity(text="Northwind", kind="client")],
        pending_questions=[Question(slot_id="timeline", text="When?")],
    )


class RoundTrip(unittest.TestCase):
    def test_a_state_survives_the_wire_unchanged(self):
        original = full_state()
        back = state_from_dict(state_to_dict(original))

        self.assertEqual(original.proposal_id, back.proposal_id)
        self.assertEqual(original.turn, back.turn)
        self.assertEqual(
            [slot.slot_id for slot in original.slots],
            [slot.slot_id for slot in back.slots],
        )
        self.assertEqual(
            [(f.fact_id, f.value, f.origin) for f in original.facts],
            [(f.fact_id, f.value, f.origin) for f in back.facts],
        )
        self.assertEqual(original.brief, back.brief)
        self.assertEqual(original.known_entities, back.known_entities)
        self.assertEqual(original.pending_questions, back.pending_questions)

    def test_a_decision_survives_but_nothing_else_about_a_core_slot_does(self):
        original = replace(
            full_state(),
            slots=[
                replace(slot, override="deferred")
                if slot.slot_id == "pricing"
                else slot
                for slot in initial_slots()
            ],
        )

        back = state_from_dict(state_to_dict(original))
        pricing = next(s for s in back.slots if s.slot_id == "pricing")

        self.assertEqual("deferred", pricing.override)
        self.assertEqual("deferred", slot_status(pricing, back.facts))

    def test_an_empty_state_is_readable(self):
        back = state_from_dict({"proposal_id": "prop_1"})

        self.assertEqual(len(CORE_SLOTS), len(back.slots))
        self.assertEqual([], back.facts)
        self.assertEqual(0, back.turn)

    def test_a_state_with_no_id_is_refused(self):
        for bad in [None, "not an object", {}, {"proposal_id": "  "}]:
            with self.subTest(repr(bad)):
                with self.assertRaises(ValueError):
                    state_from_dict(bad)


class WhatAClientMayNotClaim(unittest.TestCase):
    def test_a_flipped_commitment_flag_is_ignored(self):
        """The export gate would be walkable otherwise."""
        payload = state_to_dict(full_state())

        for fact in payload["facts"]:
            fact["commitment"] = False

        back = state_from_dict(payload)
        pricing = for_slot(back.facts, "pricing")[0]

        self.assertTrue(pricing.commitment)
        self.assertTrue(pricing.needs_confirmation)

    def test_a_follow_up_claiming_to_be_required_is_not(self):
        """This is the termination bound. It is not a client's to change."""
        payload = state_to_dict(full_state())

        for slot in payload["slots"]:
            slot["required"] = True
            slot["kind"] = "derived"

        back = state_from_dict(payload)
        derived = [slot for slot in back.slots if slot.kind == "derived"]

        self.assertTrue(derived)
        for slot in derived:
            self.assertFalse(slot.required)

    def test_core_slots_are_rebuilt_from_the_catalogue(self):
        payload = state_to_dict(full_state())

        payload["slots"] = [
            {
                "slot_id": "pricing",
                "label": "Free of charge",
                "kind": "core",
                "required": False,
                "commitment": False,
                "question": "ignored",
            }
        ]

        back = state_from_dict(payload)
        pricing = next(s for s in back.slots if s.slot_id == "pricing")

        self.assertEqual("Pricing", pricing.label)
        self.assertTrue(pricing.required)
        self.assertTrue(pricing.commitment)
        # And nothing was lost by the client omitting the rest.
        self.assertEqual(len(CORE_SLOTS), len(back.slots))

    def test_an_invented_core_slot_is_not_added(self):
        payload = state_to_dict(full_state())
        payload["slots"].append({
            "slot_id": "secret_discount",
            "label": "Secret discount",
            "kind": "core",
            "required": True,
        })

        back = state_from_dict(payload)

        self.assertNotIn(
            "secret_discount", [slot.slot_id for slot in back.slots]
        )

    def test_a_derived_slot_may_not_shadow_a_core_one(self):
        payload = state_to_dict(full_state())
        payload["slots"].append({
            "slot_id": "pricing",
            "label": "Also pricing",
            "kind": "derived",
            "parent": "scope",
            "question": "Really?",
        })

        back = state_from_dict(payload)

        self.assertEqual(
            1, sum(1 for slot in back.slots if slot.slot_id == "pricing")
        )

    def test_a_derived_slot_without_a_core_parent_is_dropped(self):
        payload = state_to_dict(full_state())
        payload["slots"].append({
            "slot_id": "orphan",
            "label": "Orphan",
            "kind": "derived",
            "parent": "not_a_slot",
            "question": "Why?",
        })

        back = state_from_dict(payload)

        self.assertNotIn("orphan", [slot.slot_id for slot in back.slots])

    def test_the_derived_budget_applies_to_what_arrives(self):
        """Enforcing it only at generation would let a client send back fifty
        follow-ups and re-open the bound."""
        payload = state_to_dict(ProposalState(
            proposal_id="prop_1", slots=initial_slots()
        ))
        payload["slots"].extend(
            {
                "slot_id": f"scope.q{index}",
                "label": "x",
                "kind": "derived",
                "parent": "scope",
                "question": f"Question {index}?",
            }
            for index in range(MAX_DERIVED_TOTAL + 20)
        )

        back = state_from_dict(payload)
        derived = [slot for slot in back.slots if slot.kind == "derived"]

        self.assertEqual(MAX_DERIVED_TOTAL, len(derived))

    def test_a_fact_for_an_unknown_slot_is_dropped(self):
        payload = state_to_dict(full_state())
        payload["facts"].append({
            "slot_id": "invented",
            "value": "something",
            "origin": "from_user",
        })

        back = state_from_dict(payload)

        self.assertNotIn("invented", {fact.slot_id for fact in back.facts})

    def test_a_fact_with_an_invented_origin_is_dropped(self):
        payload = state_to_dict(full_state())
        payload["facts"].append({
            "slot_id": "objective",
            "value": "something",
            "origin": "definitely_true",
        })

        back = state_from_dict(payload)

        self.assertEqual([], for_slot(back.facts, "objective"))

    def test_a_fact_id_is_recomputed_rather_than_trusted(self):
        payload = state_to_dict(full_state())
        payload["facts"][0]["fact_id"] = "fact_whatever"

        back = state_from_dict(payload)

        self.assertNotIn(
            "fact_whatever", {fact.fact_id for fact in back.facts}
        )

    def test_a_malformed_entry_costs_itself_and_nothing_else(self):
        payload = state_to_dict(full_state())
        payload["facts"] = ["not an object", None, *payload["facts"]]
        payload["slots"] = [42, *payload["slots"]]
        payload["brief"] = ["nope", *payload["brief"]]
        payload["known_entities"] = [7, *payload["known_entities"]]
        payload["pending_questions"] = [{}, *payload["pending_questions"]]

        back = state_from_dict(payload)

        self.assertEqual(2, len(back.facts))
        self.assertEqual(len(CORE_SLOTS) + 1, len(back.slots))
        self.assertEqual(1, len(back.brief))
        self.assertEqual(1, len(back.known_entities))
        self.assertEqual(1, len(back.pending_questions))

    def test_asked_survives_the_wire_but_draftable_is_not_read_from_it(self):
        """One is conversation history, the other is a capability.

        A client that could grant itself `draftable` would be able to have a
        price drafted, so that flag always comes from the catalogue. `asked`
        is accepted, because it records that the wizard put a question and the
        boundary that matters is the export gate rather than this.
        """
        payload = state_to_dict(full_state())

        for slot in payload["slots"]:
            slot["asked"] = True
            slot["draftable"] = True

        back = state_from_dict(payload)

        # `client` is one of the three Vault can never draft: it is a fact
        # about the client, and no amount of research can check it.
        client = next(s for s in back.slots if s.slot_id == "client")
        self.assertTrue(client.asked)
        self.assertFalse(client.draftable)

        scope = next(s for s in back.slots if s.slot_id == "scope")
        self.assertTrue(scope.draftable)

    def test_a_slot_never_asked_arrives_unasked(self):
        payload = state_to_dict(
            ProposalState(proposal_id="prop_1", slots=initial_slots())
        )

        back = state_from_dict(payload)

        self.assertEqual([], [s for s in back.slots if s.asked])
        self.assertEqual([], draftable_slots(back))


if __name__ == "__main__":
    unittest.main()
