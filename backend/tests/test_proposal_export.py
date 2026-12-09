"""Getting the proposal out of the building.

Three things are being protected.

**The gate holds.** Anything a model supplied that no person has read stops the
export, and the refusal names what to go and look at. This is the last check
before a commitment nobody made reaches a client, and it is the reason the fact
ledger records an origin at all.

**The document is a document.** Real Word headings, real tables, real list
items, so a consultant can restyle and edit it rather than retyping it. A
section whose shape came back wrong keeps its words.

**The internal copy is unmistakably internal.** The annotated version carries
provenance for every value and the figures that trace to nothing, and says so
at the top. The client-facing one carries neither.

Nothing here spawns a process, reaches Ollama, or touches the network. Rendering
a docx is pure CPU.
"""

from __future__ import annotations

import io
import unittest

from docx import Document

from proposal.export import (
    DocxExporter,
    ExportSection,
    blocked_reason,
    filename_for,
)
from proposal.ledger import make_fact
from proposal.model import ProposalState
from proposal.slots import initial_slots
from proposal.wire import sections_from_dict
from timing_capture import capture_timing


def state(**values) -> ProposalState:
    """A ledger from slot_id -> value, or slot_id -> (value, origin)."""
    facts = []

    for slot_id, given in values.items():
        value, origin = given if isinstance(given, tuple) else (given, "from_user")
        facts.append(make_fact(slot_id, value, origin))

    return ProposalState(
        proposal_id="prop_test",
        turn=6,
        slots=initial_slots(),
        facts=facts,
    )


def rendered(current: ProposalState, sections, *, annotated: bool = False):
    """The exported file, reopened. Asserting on bytes proves nothing."""
    data = DocxExporter().render(current, list(sections), annotated=annotated)
    return Document(io.BytesIO(data))


def texts(document) -> list[str]:
    return [paragraph.text for paragraph in document.paragraphs]


class TheExportGate(unittest.TestCase):
    """The reason the ledger records an origin."""

    def test_a_ledger_nobody_guessed_at_passes(self):
        current = state(client="Northwind", pricing="Fixed fee of 40,000")

        self.assertIsNone(blocked_reason(current))

    def test_something_the_model_drafted_blocks_until_it_is_read(self):
        current = state(
            client="Northwind",
            proposed_solution=("A phased migration.", "model_assumed"),
        )

        reason = blocked_reason(current)

        self.assertIsNotNone(reason)
        # Names the item, so nobody has to hunt the checklist for it.
        self.assertIn("Proposed solution", reason)

    def test_a_drafted_value_blocks_even_when_it_is_not_binding(self):
        """`model_assumed` gates regardless of the commitment flag. A drafted
        solution is exactly what must not go out unread."""
        current = state(
            success_criteria=("Adoption above 80%.", "model_assumed"),
        )

        self.assertIsNotNone(blocked_reason(current))

    def test_confirming_clears_it(self):
        current = state(scope=("Two portals.", "model_assumed"))
        confirmed = ProposalState(
            proposal_id=current.proposal_id,
            turn=current.turn,
            slots=current.slots,
            facts=[
                make_fact(
                    fact.slot_id, fact.value, fact.origin, confirmed=True
                )
                for fact in current.facts
            ],
        )

        self.assertIsNotNone(blocked_reason(current))
        self.assertIsNone(blocked_reason(confirmed))

    def test_the_refusal_reads_as_a_sentence_either_way(self):
        one = blocked_reason(state(scope=("A.", "model_assumed")))
        two = blocked_reason(
            state(
                scope=("A.", "model_assumed"),
                pricing=("B.", "model_assumed"),
            )
        )

        self.assertIn("1 value", one)
        self.assertIn("has not been read", one)
        self.assertIn("Confirm it", one)
        self.assertIn("2 values", two)
        self.assertIn("have not been read", two)
        self.assertIn("Confirm them", two)


class TheDocument(unittest.TestCase):
    def test_sections_land_in_document_order_under_real_headings(self):
        document = rendered(
            state(client="Northwind"),
            [
                ExportSection(3, "Objectives", "bullets", "- Consolidate."),
                ExportSection(2, "Understanding", "prose", "They run two portals."),
            ],
        )

        headings = [
            paragraph.text
            for paragraph in document.paragraphs
            if paragraph.style.name.startswith("Heading")
        ]

        # Written in dependency order, read in document order.
        self.assertEqual(["Understanding", "Objectives"], headings)
        # The title is the document's Title style, so the section headings are
        # Heading 1 and Word's navigation pane lists exactly the sections.
        self.assertEqual("Proposal for Northwind", texts(document)[0])

    def test_a_table_becomes_a_table(self):
        body = (
            "| Deliverable | Format |\n"
            "| --- | --- |\n"
            "| Migration plan | PDF |\n"
            "| Workflows | In portal |\n"
        )
        document = rendered(
            state(), [ExportSection(6, "Deliverables", "table", body)]
        )

        self.assertEqual(1, len(document.tables))
        table = document.tables[0]
        # Header plus two rows, and the separator dropped as scaffolding.
        self.assertEqual(3, len(table.rows))
        self.assertEqual("Deliverable", table.rows[0].cells[0].text)
        self.assertEqual("In portal", table.rows[2].cells[1].text)

    def test_bullets_become_list_items(self):
        document = rendered(
            state(),
            [ExportSection(3, "Objectives", "bullets", "- One thing.\n- Another.")],
        )

        bullets = [
            paragraph.text
            for paragraph in document.paragraphs
            if paragraph.style.name == "List Bullet"
        ]

        self.assertEqual(["One thing.", "Another."], bullets)

    def test_prose_keeps_its_paragraphs(self):
        document = rendered(
            state(),
            [ExportSection(2, "Understanding", "prose", "First.\n\nSecond.")],
        )

        self.assertIn("First.", texts(document))
        self.assertIn("Second.", texts(document))

    def test_a_section_that_came_back_the_wrong_shape_keeps_its_words(self):
        """Shape mismatch is reported upstream. Losing the text over it would
        be a worse outcome than a section that needs reformatting."""
        document = rendered(
            state(),
            [ExportSection(3, "Objectives", "bullets", "Just a paragraph.")],
        )

        self.assertIn("Just a paragraph.", texts(document))

    def test_a_short_table_row_keeps_the_row(self):
        body = "| A | B |\n| --- | --- |\n| only one |\n"
        document = rendered(state(), [ExportSection(6, "Deliverables", "table", body)])

        table = document.tables[0]
        self.assertEqual(2, len(table.rows))
        self.assertEqual("only one", table.rows[1].cells[0].text)
        self.assertEqual("", table.rows[1].cells[1].text)

    def test_the_file_is_named_after_the_client_and_the_day(self):
        name = filename_for(state(client="Northwind Retail Group"), "docx")

        self.assertTrue(name.startswith("northwind-retail-group-proposal-"))
        self.assertTrue(name.endswith(".docx"))

    def test_a_proposal_with_no_client_still_gets_a_filename(self):
        self.assertTrue(filename_for(state(), "docx").startswith("proposal-proposal-"))

    def test_the_export_reports_its_timing(self):
        with capture_timing() as captured:
            rendered(state(), [ExportSection(3, "Objectives", "bullets", "- One.")])

        line = captured.of("proposal")[0]
        self.assertEqual("export", line["stage"])
        self.assertEqual("docx", line["fmt"])
        self.assertIn("total_ms", line)


class TheInternalCopy(unittest.TestCase):
    def test_it_says_it_is_internal_at_the_top(self):
        document = rendered(
            state(client="Northwind"),
            [ExportSection(2, "Understanding", "prose", "Text.")],
            annotated=True,
        )

        self.assertTrue(
            any("Not for sending" in text for text in texts(document)),
            "an internal copy that does not say so is the whole risk",
        )

    def test_every_value_carries_where_it_came_from(self):
        document = rendered(
            state(
                client="Northwind",
                scope=("Two portals.", "model_assumed"),
            ),
            [ExportSection(2, "Understanding", "prose", "Text.")],
            annotated=True,
        )

        cells = [
            cell.text
            for table in document.tables
            for row in table.rows
            for cell in row.cells
        ]

        self.assertIn("drafted by Vault", cells)
        self.assertIn("you said", cells)
        # Read yet? The drafted one has not been.
        self.assertIn("no", cells)

    def test_untraceable_figures_are_marked(self):
        document = rendered(
            state(),
            [
                ExportSection(
                    8, "Timeline", "prose", "It runs 16 weeks.", ("16 weeks",)
                )
            ],
            annotated=True,
        )

        self.assertTrue(
            any("16 weeks" in text and "Not traceable" in text
                for text in texts(document))
        )

    def test_the_client_facing_copy_carries_none_of_it(self):
        plain = rendered(
            state(client="Northwind", scope=("Two portals.", "model_assumed")),
            [
                ExportSection(
                    8, "Timeline", "prose", "It runs 16 weeks.", ("16 weeks",)
                )
            ],
        )

        joined = " ".join(texts(plain))

        self.assertNotIn("Not for sending", joined)
        self.assertNotIn("Not traceable", joined)
        self.assertEqual([], plain.tables)


class SectionsComingBack(unittest.TestCase):
    """The browser holds the document, so it arrives as user input."""

    def test_structure_comes_from_the_catalogue_not_the_payload(self):
        [section] = sections_from_dict(
            [{"section_id": "pricing", "body": "text", "number": 1, "shape": "prose"}]
        )

        # Pricing is a table, late in the document, whatever the payload says.
        self.assertEqual("table", section.shape)
        self.assertNotEqual(1, section.number)

    def test_an_edited_title_survives(self):
        [section] = sections_from_dict(
            [{"section_id": "pricing", "title": "Investment", "body": "text"}]
        )

        self.assertEqual("Investment", section.title)

    def test_an_unknown_section_is_dropped(self):
        self.assertEqual(
            [], sections_from_dict([{"section_id": "invented", "body": "text"}])
        )

    def test_a_failed_section_is_not_exported(self):
        self.assertEqual(
            [],
            sections_from_dict(
                [{"section_id": "pricing", "body": "", "status": "failed"}]
            ),
        )

    def test_an_empty_body_is_dropped(self):
        self.assertEqual(
            [], sections_from_dict([{"section_id": "pricing", "body": "   "}])
        )

    def test_the_same_section_twice_lands_once(self):
        sections = sections_from_dict(
            [
                {"section_id": "pricing", "body": "first"},
                {"section_id": "pricing", "body": "second"},
            ]
        )

        self.assertEqual(1, len(sections))
        self.assertEqual("first", sections[0].body)

    def test_rubbish_does_not_crash_it(self):
        self.assertEqual([], sections_from_dict(None))
        self.assertEqual([], sections_from_dict(["", 3, {}, {"body": "x"}]))


if __name__ == "__main__":
    unittest.main()
