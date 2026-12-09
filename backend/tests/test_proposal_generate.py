"""Writing the proposal, section by section.

Three things are being protected.

**The dependency map does its three jobs.** Inclusion, order and staleness all
come out of one column, which is why proposal types are not needed. If any of
the three stops falling out of it, the design has quietly grown a second rule.

**Nothing untraceable passes unnoticed.** A figure in the prose that appears
nowhere in the ledger is the failure mode that matters: it is a commitment
nobody made, in a document a client signs. It is reported rather than deleted,
because the consultant is the one who decides whether the model rounded a
number or invented it.

**A failed section costs itself.** One bad response leaves the rest standing.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import unittest

from proposal.generate import SectionGenerator, untraceable_figures
from proposal.ledger import make_fact
from proposal.model import ProposalState
from proposal.sections import BY_ID, SECTIONS, included, stale_for
from proposal.slots import initial_slots
from timing_capture import capture_timing


def state(*slot_ids, values=None) -> ProposalState:
    values = values or {}
    return ProposalState(
        proposal_id="prop_test",
        turn=5,
        slots=initial_slots(),
        facts=[
            make_fact(
                slot_id,
                values.get(slot_id, f"Something about {slot_id}."),
                "from_user",
            )
            for slot_id in slot_ids
        ],
    )


class FakeGenerationModel:
    """Stands in for the model server. Returns a scripted body per call."""

    def __init__(self, bodies=("A written section.",), fail_on=()):
        self.bodies = list(bodies)
        self.fail_on = set(fail_on)
        self.prompts: list[str] = []

    def generate(self, request):
        raise AssertionError("sections stream; generate must not be used")

    def stream(self, request):
        prompt = request.messages[0].content
        self.prompts.append(prompt)

        for marker in self.fail_on:
            if marker in prompt:
                raise RuntimeError("the model fell over")

        body = self.bodies.pop(0) if self.bodies else "A written section."
        # Split so the caller sees more than one piece, as a real stream does.
        midpoint = max(1, len(body) // 2)
        yield body[:midpoint]
        yield body[midpoint:]

    def health(self):
        return True


def generator(model=None):
    from generation.service import GenerationService

    return SectionGenerator(GenerationService(model or FakeGenerationModel()))


class TheDependencyMap(unittest.TestCase):
    """One column, three jobs."""

    def test_a_section_appears_when_its_facts_do(self):
        titles = {spec.section_id for spec in included({"pricing"})}

        self.assertIn("pricing", titles)
        self.assertNotIn("deliverables", titles)

    def test_a_section_with_no_requirements_always_appears(self):
        titles = {spec.section_id for spec in included(set())}

        # The two that read the whole document rather than a slot.
        self.assertEqual({"executive_summary", "next_steps"}, titles)

    def test_a_thin_proposal_gets_a_short_document(self):
        """The whole of "not every proposal needs every section", with no
        types and no rules table."""
        thin = {spec.section_id for spec in included({"client", "objective"})}
        full = {
            spec.section_id
            for spec in included({slot.slot_id for slot in initial_slots()})
        }

        self.assertLess(len(thin), len(full))
        self.assertEqual(len(SECTIONS), len(full))

    def test_the_summary_is_written_last(self):
        """It reads finished sections rather than re-deriving them from the
        ledger and arriving somewhere subtly different."""
        order = [spec.section_id for spec in generator().plan(
            state("client", "objective", "current_situation", "scope",
                  "deliverables", "timeline", "pricing", "proposed_solution")
        )]

        self.assertEqual("next_steps", order[-1])
        self.assertGreater(
            order.index("executive_summary"), order.index("scope_of_work")
        )

    def test_changing_a_slot_marks_only_what_reads_it(self):
        stale = stale_for({"timeline"})

        self.assertIn("timeline", stale)
        self.assertIn("approach", stale)
        self.assertIn("pricing", stale)
        # Nothing that does not read the timeline.
        self.assertNotIn("understanding", stale)
        self.assertNotIn("objectives", stale)

    def test_the_summary_is_stale_whenever_anything_moves(self):
        self.assertIn("executive_summary", stale_for({"objective"}))
        self.assertIn("executive_summary", stale_for({"pricing"}))

    def test_changing_nothing_makes_nothing_stale(self):
        self.assertEqual(set(), stale_for(set()))

    def test_every_spec_declares_what_it_needs(self):
        for spec in SECTIONS:
            with self.subTest(spec.section_id):
                self.assertTrue(spec.title)
                self.assertTrue(spec.budget)
                self.assertIn(spec.shape, {"prose", "bullets", "table"})
                # A table without columns produces an unpredictable shape.
                if spec.shape == "table":
                    self.assertTrue(spec.columns)
                # Anything it requires, it must also read.
                for slot_id in spec.requires:
                    self.assertIn(slot_id, spec.depends_on)


class Traceability(unittest.TestCase):
    """The generation-side half of the rule the fact ledger exists for."""

    def setUp(self):
        self.state = state(
            "timeline",
            "pricing",
            values={
                "timeline": "Eight weeks, delivered in two phases, finishing in March.",
                "pricing": "Fixed fee of 40,000 for the whole engagement.",
            },
        )

    def test_a_figure_from_the_ledger_passes(self):
        body = "The engagement runs for 8 weeks and completes in March."

        self.assertEqual([], untraceable_figures(body, self.state))

    def test_a_figure_nobody_wrote_is_reported(self):
        body = "The engagement runs for 12 weeks."

        self.assertEqual(["12 weeks"], untraceable_figures(body, self.state))

    def test_money_is_checked(self):
        clean = "The fee is 40,000."
        invented = "The fee is 65,000."

        self.assertEqual([], untraceable_figures(clean, self.state))
        self.assertEqual(["65,000"], untraceable_figures(invented, self.state))

    def test_a_month_nobody_named_is_reported(self):
        body = "Delivery completes in September."

        self.assertEqual(["September"], untraceable_figures(body, self.state))

    def test_formatting_differences_do_not_create_false_alarms(self):
        """"40,000" in the prose and "40000" in a fact are the same number."""
        current = state("pricing", values={"pricing": "Fixed fee of 40000."})

        self.assertEqual([], untraceable_figures("The fee is 40,000.", current))

    def test_a_spelled_out_number_matches_its_digits(self):
        """The ledger says "Eight weeks" and the prose says "8 weeks". Same
        commitment, and flagging it would bury the figure that is invented."""
        current = state("timeline", values={"timeline": "Eight weeks."})

        self.assertEqual([], untraceable_figures("It runs 8 weeks.", current))
        self.assertEqual(
            ["9 weeks"], untraceable_figures("It runs 9 weeks.", current)
        )

    def test_structure_is_not_mistaken_for_a_commitment(self):
        """A numbered phase and a table separator are scaffolding. Flagging
        them would bury the one figure that matters."""
        body = (
            "| Phase | Duration |\n"
            "| --- | --- |\n"
            "| 1. Discovery | 2 weeks |\n"
        )
        current = state(
            "timeline", values={"timeline": "Two phases over 2 weeks each."}
        )

        self.assertEqual([], untraceable_figures(body, current))

    def test_a_figure_from_any_slot_counts(self):
        """Checked against the whole ledger, not this section's own slots. A
        number a person put anywhere is a number a person put there."""
        body = "Delivery covers 40,000 in fees across eight weeks."

        self.assertEqual([], untraceable_figures(body, self.state))


class WritingASection(unittest.TestCase):
    def spec(self, section_id):
        return BY_ID[section_id]

    def test_a_section_comes_back_written_and_checked(self):
        model = FakeGenerationModel(["- Consolidate onto one CRM.\n- Shorten reporting."])
        section = generator(model).write(
            state("objective"), self.spec("objectives")
        )

        self.assertEqual("ok", section.status)
        self.assertEqual("Objectives", section.title)
        self.assertIn("Consolidate onto one CRM", section.body)
        self.assertEqual([], section.untraceable)
        self.assertFalse(section.shape_mismatch)

    def test_a_repeated_heading_is_stripped(self):
        """The document supplies its own headings; a second copy inside the
        body renders as a duplicate in Word."""
        model = FakeGenerationModel(["## Objectives\n\n- One thing."])
        section = generator(model).write(
            state("objective"), self.spec("objectives")
        )

        self.assertTrue(section.body.startswith("- One thing"))

    def test_the_wrong_shape_is_noticed_but_not_fatal(self):
        model = FakeGenerationModel(["Just a paragraph, no bullets at all."])
        section = generator(model).write(
            state("objective"), self.spec("objectives")
        )

        self.assertEqual("ok", section.status)
        self.assertTrue(section.shape_mismatch)

    def test_an_invented_figure_is_reported_not_removed(self):
        """A flagged section with a visible flag is more useful than a
        silently edited one."""
        model = FakeGenerationModel(["The work takes 16 weeks."])
        current = state("timeline", values={"timeline": "Eight weeks."})

        section = generator(model).write(current, self.spec("timeline"))

        self.assertEqual(["16 weeks"], section.untraceable)
        # Still there. The consultant decides.
        self.assertIn("16 weeks", section.body)

    def test_a_failed_section_costs_itself(self):
        model = FakeGenerationModel(fail_on=("Objectives",))
        section = generator(model).write(
            state("objective"), self.spec("objectives")
        )

        self.assertEqual("failed", section.status)
        self.assertEqual("RuntimeError", section.error)
        self.assertEqual("", section.body)

    def test_a_section_only_sees_the_slots_it_reads(self):
        """A Pricing section handed the current-situation narrative can wander
        into it."""
        model = FakeGenerationModel()
        current = state(
            "pricing",
            "current_situation",
            values={
                "pricing": "Fixed fee.",
                "current_situation": "A LONG NARRATIVE ABOUT THE PAST.",
            },
        )

        generator(model).write(current, self.spec("pricing"))

        self.assertIn("Fixed fee.", model.prompts[0])
        self.assertNotIn("A LONG NARRATIVE", model.prompts[0])

    def test_a_section_that_reads_everything_sees_everything(self):
        model = FakeGenerationModel()
        current = state(
            "pricing",
            "current_situation",
            values={
                "pricing": "Fixed fee.",
                "current_situation": "A LONG NARRATIVE ABOUT THE PAST.",
            },
        )

        generator(model).write(
            current,
            self.spec("executive_summary"),
            written=[("Pricing", "The fee is fixed.")],
        )

        prompt = model.prompts[0]
        self.assertIn("A LONG NARRATIVE", prompt)
        # And the sections already written, which is why it goes last.
        self.assertIn("The fee is fixed.", prompt)

    def test_a_table_section_is_told_its_columns(self):
        model = FakeGenerationModel()
        generator(model).write(state("deliverables"), self.spec("deliverables"))

        self.assertIn("Deliverable | Description | Format", model.prompts[0])

    def test_a_section_reports_its_timing(self):
        with capture_timing() as captured:
            generator().write(state("objective"), self.spec("objectives"))

        line = captured.of("section")[0]
        self.assertEqual("objectives", line["section_id"])
        self.assertIn("ttft_ms", line)
        self.assertEqual("ok", line["status"])


if __name__ == "__main__":
    unittest.main()
