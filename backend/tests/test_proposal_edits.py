"""Changing a proposal after it has been written.

Three things are being protected.

**The two kinds of edit stay apart.** Changing a fact invalidates every section
that reads it; changing how a section reads invalidates nothing. Confusing them
either rewrites three sections nobody asked to rewrite, or leaves two sections
quietly contradicting the ledger.

**A rewritten value keeps its author.** The new value is produced by a model
reading an instruction, and a model that turns "about four months" into "16
weeks" has invented a commitment. Every figure in the value has to appear in
what the person typed, or the value is gated like anything else the model
supplied.

**Ambiguity comes back as a question.** Rewriting the wrong section costs
minutes on this hardware; asking costs one sentence.

Nothing here spawns a Claude process or touches the network: the client is a
scripted double.
"""

from __future__ import annotations

import unittest

from claude.model import ClaudeResponse
from proposal.edits import (
    EditInterpreter,
    LedgerEdit,
    ProseEdit,
    UnclearEdit,
    apply_ledger_edit,
)
from proposal.ledger import for_slot, make_fact, unconfirmed_assumptions
from proposal.model import ProposalState
from proposal.slots import initial_slots
from timing_capture import capture_timing

WRITTEN = {"understanding", "timeline", "approach", "pricing", "executive_summary"}


def state(**values) -> ProposalState:
    return ProposalState(
        proposal_id="prop_test",
        turn=6,
        slots=initial_slots(),
        facts=[
            make_fact(slot_id, value, "from_user")
            for slot_id, value in values.items()
        ],
    )


class FakeClaude:
    """Returns a scripted JSON body, and records what it was asked."""

    def __init__(self, body: str, *, fail: bool = False):
        self.body = body
        self.fail = fail
        self.prompts: list[str] = []

    async def run(self, request):
        self.prompts.append(request.prompt)
        if self.fail:
            return ClaudeResponse(text="", success=False, error="claude fell over")
        return ClaudeResponse(text=self.body, success=True, error=None)


async def interpret(body, current, instruction, written=WRITTEN, **kwargs):
    client = FakeClaude(body, **kwargs)
    edit = await EditInterpreter(client=client).interpret(
        current, instruction, written
    )
    return edit, client


class TellingTheTwoApart(unittest.IsolatedAsyncioTestCase):
    async def test_a_changed_commitment_is_a_ledger_edit(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "Sixteen weeks."}',
            state(timeline="Eight weeks."),
            "make it sixteen weeks",
        )

        self.assertIsInstance(edit, LedgerEdit)
        self.assertEqual("timeline", edit.slot_id)
        self.assertEqual("Sixteen weeks.", edit.value)

    async def test_a_ledger_edit_names_every_section_that_reads_the_slot(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "Sixteen weeks."}',
            state(timeline="Eight weeks."),
            "make it sixteen weeks",
        )

        self.assertIn("timeline", edit.stale)
        self.assertIn("approach", edit.stale)
        self.assertIn("pricing", edit.stale)
        # Always, because it reads the whole document.
        self.assertIn("executive_summary", edit.stale)
        # Not the one that does not read the timeline.
        self.assertNotIn("understanding", edit.stale)

    async def test_it_never_promises_to_rewrite_a_section_nobody_wrote(self):
        """The stale list is what the next step is asked to regenerate. A
        section that was never generated cannot be regenerated."""
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "Sixteen weeks."}',
            state(timeline="Eight weeks."),
            "make it sixteen weeks",
            written={"timeline"},
        )

        self.assertEqual(("timeline",), edit.stale)

    async def test_a_wording_change_touches_one_section_and_no_fact(self):
        edit, _ = await interpret(
            '{"kind": "prose", "section_id": "executive_summary",'
            ' "note": "Shorter."}',
            state(timeline="Eight weeks."),
            "make the summary shorter",
        )

        self.assertIsInstance(edit, ProseEdit)
        self.assertEqual("executive_summary", edit.section_id)
        self.assertEqual("Shorter.", edit.note)


class WhoWroteTheNewValue(unittest.IsolatedAsyncioTestCase):
    """The gate, applied at the one point a value changes hands."""

    async def test_a_value_the_person_typed_is_theirs(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "Sixteen weeks."}',
            state(timeline="Eight weeks."),
            "change the timeline to sixteen weeks",
        )

        self.assertEqual("from_user", edit.origin)
        self.assertEqual((), edit.invented)
        self.assertFalse(edit.needs_confirmation)

    async def test_a_figure_the_person_did_not_type_is_the_models(self):
        """"About four months" is not "16 weeks". The model may well be right,
        and it still has to be read before it can leave."""
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "16 weeks."}',
            state(timeline="Eight weeks."),
            "make it about four months",
        )

        self.assertEqual("model_assumed", edit.origin)
        self.assertEqual(("16 weeks",), edit.invented)
        self.assertTrue(edit.needs_confirmation)

    async def test_the_same_number_written_differently_is_not_an_invention(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "pricing", "value": "A fixed fee of 40,000."}',
            state(pricing="Day rate."),
            "make it a fixed fee of 40000",
        )

        self.assertEqual("from_user", edit.origin)

    async def test_a_value_with_no_figures_at_all_is_theirs(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "exclusions",'
            ' "value": "Content migration is excluded."}',
            state(scope="Two portals."),
            "add that content migration is out of scope",
        )

        self.assertEqual("from_user", edit.origin)

    async def test_a_gated_edit_reaches_the_export_gate(self):
        """The whole point of the origin. End to end, through the ledger."""
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "timeline", "value": "16 weeks."}',
            state(timeline="Eight weeks."),
            "make it about four months",
        )

        updated = apply_ledger_edit(state(timeline="Eight weeks."), edit)

        self.assertEqual(1, len(unconfirmed_assumptions(updated)))


class WhenItCannotTell(unittest.IsolatedAsyncioTestCase):
    async def test_an_unknown_slot_becomes_a_question(self):
        edit, _ = await interpret(
            '{"kind": "fact", "slot_id": "invented_slot", "value": "x"}',
            state(timeline="Eight weeks."),
            "change the thing",
        )

        self.assertIsInstance(edit, UnclearEdit)

    async def test_a_section_that_was_never_written_becomes_a_question(self):
        edit, _ = await interpret(
            '{"kind": "prose", "section_id": "deliverables", "note": "Shorter."}',
            state(timeline="Eight weeks."),
            "shorten the deliverables",
        )

        self.assertIsInstance(edit, UnclearEdit)
        self.assertIn("section", edit.reason.lower())

    async def test_an_empty_instruction_costs_no_call(self):
        client = FakeClaude("{}")
        edit = await EditInterpreter(client=client).interpret(
            state(timeline="Eight weeks."), "   ", WRITTEN
        )

        self.assertIsInstance(edit, UnclearEdit)
        self.assertEqual([], client.prompts)

    async def test_a_model_that_fails_raises_rather_than_guessing(self):
        with self.assertRaises(RuntimeError):
            await interpret(
                "{}", state(timeline="Eight weeks."), "make it longer", fail=True
            )

    async def test_the_model_is_shown_what_it_may_name(self):
        _, client = await interpret(
            '{"kind": "prose", "section_id": "timeline", "note": "Shorter."}',
            state(timeline="Eight weeks."),
            "shorten the timeline section",
            written={"timeline"},
        )

        prompt = client.prompts[0]
        self.assertIn("timeline", prompt)
        self.assertIn("Eight weeks.", prompt)
        # A section nobody wrote is not offered.
        self.assertNotIn("deliverables:", prompt)


class ApplyingIt(unittest.TestCase):
    def test_the_old_value_does_not_survive_beside_the_new_one(self):
        """Two answers to one question is how a proposal contradicts itself,
        and the generator would be handed both."""
        before = state(timeline="Eight weeks.")
        edit = LedgerEdit(
            slot_id="timeline",
            value="Sixteen weeks.",
            origin="from_user",
            stale=("timeline",),
        )

        after = apply_ledger_edit(before, edit)
        values = [fact.value for fact in for_slot(after.facts, "timeline")]

        self.assertEqual(["Sixteen weeks."], values)

    def test_nothing_else_in_the_ledger_moves(self):
        before = state(timeline="Eight weeks.", pricing="Fixed fee.")
        after = apply_ledger_edit(
            before,
            LedgerEdit("timeline", "Sixteen weeks.", "from_user", ()),
        )

        self.assertEqual(
            ["Fixed fee."],
            [fact.value for fact in for_slot(after.facts, "pricing")],
        )


class Reporting(unittest.IsolatedAsyncioTestCase):
    async def test_an_edit_reports_its_timing(self):
        with capture_timing() as captured:
            await interpret(
                '{"kind": "fact", "slot_id": "timeline", "value": "Sixteen weeks."}',
                state(timeline="Eight weeks."),
                "make it sixteen weeks",
            )

        line = captured.of("stage")[-1]
        self.assertEqual("edit", line["stage"])
        self.assertEqual("LedgerEdit", line["kind"])
        self.assertGreater(line["stale"], 0)


if __name__ == "__main__":
    unittest.main()
