"""Reading an uploaded brief into the ledger.

The stage exists so a consultant who has just uploaded a twelve-page RFP is not
then asked who the client is. Everything it can get wrong, it gets wrong
quietly, so the tests are mostly about refusal:

  - a value for a slot that does not exist is dropped
  - a value pointing at a segment that does not exist is dropped
  - a value with no location at all is dropped, because it cannot be checked
  - an extraction that yields nothing is a good outcome, not an error

And one thing it must never do: send a client's name to Claude.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

from __future__ import annotations

import json
import unittest

from documents.model import DocumentSegment, ParsedDocument
from proposal.intake import collect_brief
from proposal.parser import ProposalParser
from proposal.service import ProposalService
from proposal.slots import initial_slots
from review.model import DocumentProvenance, ReviewDocument
from sanitize.model import Entity
from timing_capture import capture_timing

CLIENT = "Northwind Traders"


def make_document(name="rfp.txt", segments=3) -> ReviewDocument:
    return ReviewDocument(
        document_id="doc_brief00001",
        provenance=DocumentProvenance(origin="upload", internal_path=name),
        parsed=ParsedDocument(
            name=name,
            file_type="txt",
            content="body",
            metadata={},
            segments=[
                DocumentSegment(
                    index=index,
                    kind="block",
                    locator=f"p. {index + 1}",
                    text=f"segment {index}",
                )
                for index in range(segments)
            ],
        ),
    )


def extraction(*entries) -> str:
    return json.dumps({"facts": list(entries)})


def entry(slot_id="client", value="Northwind Traders", segment_index=0):
    return {
        "slot_id": slot_id,
        "value": value,
        "segment_index": segment_index,
    }


class FakeClaudeClient:
    """Returns a scripted response, matching ClaudeClient's contract."""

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


class StubDetector:
    """The semantic sanitizer layer, held still."""

    def __init__(self, entities):
        self._entities = entities

    def detect(self, text):
        return [entity for entity in self._entities if entity.text in text]


class FakeLocalModel:
    """Stands in for the on-machine sanitizer model."""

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


class Intake(unittest.TestCase):
    def test_nothing_uploaded_is_the_build_from_scratch_path(self):
        """The one place the builder's intake differs from the reviewer's.

        A review of no documents is a contradiction. A proposal started from
        nothing is one of the two ways in.
        """
        with capture_timing() as captured:
            documents, failures = collect_brief([])

        self.assertEqual(([], []), (documents, failures))
        self.assertEqual(
            "from_scratch", captured.of("proposal_intake")[0]["status"]
        )

    def test_a_brief_is_parsed_and_an_unreadable_file_is_reported(self):
        documents, failures = collect_brief([
            ("brief.txt", b"The client wants a CRM.\n\nBudget is 40,000."),
            ("broken.pdf", b"not a pdf at all"),
        ])

        self.assertEqual(1, len(documents))
        self.assertEqual(1, len(failures))
        self.assertEqual("parse", failures[0].stage)
        # Segments came through, so extracted facts can carry a real locator.
        self.assertTrue(documents[0].parsed.segments)

    def test_intake_reports_its_timing_without_the_filename(self):
        with capture_timing() as captured:
            collect_brief([(f"{CLIENT} RFP.txt", b"some text")])

        line = captured.of("proposal_intake")[0]
        self.assertEqual(1, line["documents"])
        self.assertNotIn(CLIENT, json.dumps(captured.records))


class ParsingAnExtraction(unittest.TestCase):
    def setUp(self):
        self.parser = ProposalParser()
        self.document = make_document()
        self.slots = initial_slots()

    def parse(self, text):
        return self.parser.parse_fact_extraction(text, self.document, self.slots)

    def test_a_valid_entry_becomes_a_fact_with_a_real_locator(self):
        facts = self.parse(extraction(entry(segment_index=2)))

        self.assertEqual(1, len(facts))
        fact = facts[0]
        self.assertEqual("client", fact.slot_id)
        self.assertEqual("Northwind Traders", fact.value)
        self.assertEqual("from_document", fact.origin)
        # The document's own locator, never anything the model wrote.
        self.assertEqual("p. 3", fact.evidence)
        self.assertFalse(fact.confirmed)

    def test_commitment_comes_from_the_catalogue_not_the_response(self):
        facts = self.parse(
            extraction({
                "slot_id": "pricing",
                "value": "Fixed fee",
                "segment_index": 0,
                # Ignored on purpose. A model does not get a vote on whether a
                # price binds the firm.
                "commitment": False,
            })
        )

        self.assertTrue(facts[0].commitment)

    def test_an_unknown_slot_is_dropped_and_the_rest_survives(self):
        facts = self.parse(
            extraction(
                entry(slot_id="invented_slot"),
                entry(slot_id="objective", value="Grow revenue"),
            )
        )

        self.assertEqual(["objective"], [fact.slot_id for fact in facts])

    def test_a_segment_that_does_not_exist_is_dropped(self):
        facts = self.parse(
            extraction(
                entry(segment_index=99),
                entry(slot_id="objective", value="Grow revenue", segment_index=1),
            )
        )

        self.assertEqual(["objective"], [fact.slot_id for fact in facts])

    def test_an_entry_with_no_location_is_dropped(self):
        """A value nobody can check against the brief. The wizard asking the
        question is a better outcome than an unverifiable answer."""
        cases = {
            "missing": {"slot_id": "client", "value": "Someone"},
            "null": entry(segment_index=None),
            "boolean": entry(segment_index=True),
            "string": entry(segment_index="0"),
        }

        for name, bad in cases.items():
            with self.subTest(name):
                self.assertEqual([], self.parse(extraction(bad)))

    def test_an_empty_value_is_dropped(self):
        self.assertEqual([], self.parse(extraction(entry(value="   "))))

    def test_an_empty_extraction_is_a_good_outcome(self):
        """A brief that settles nothing is normal. It means the wizard asks."""
        self.assertEqual([], self.parse(extraction()))

    def test_structural_garbage_still_raises(self):
        for name, text in {
            "not json": "Here is what I found in the brief.",
            "not an object": "[1, 2, 3]",
            "facts not a list": json.dumps({"facts": "client is Northwind"}),
        }.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.parse(text)

    def test_a_document_with_no_segments_yields_nothing(self):
        """It was presented as one unanchored block, so there is no location to
        resolve to and claiming one would be false."""
        parser = ProposalParser()
        document = make_document(segments=0)

        self.assertEqual(
            [],
            parser.parse_fact_extraction(
                extraction(entry()), document, self.slots
            ),
        )


class TheExtractionStage(unittest.IsolatedAsyncioTestCase):
    def build(self, responses, entities=()):
        client = FakeClaudeClient(responses)
        service = ProposalService(
            client=client,
            sanitizer_model_server=FakeLocalModel(),
            detector=StubDetector(list(entities)) if entities else None,
        )
        return service, client

    async def test_no_documents_means_no_model_call(self):
        service, client = self.build([])

        result = await service.extract_facts([], initial_slots())

        self.assertEqual([], result.facts)
        self.assertEqual([], client.prompts)
        self.assertIsNotNone(result.registry)

    async def test_facts_from_two_documents_land_in_one_ledger(self):
        service, client = self.build([
            FakeResponse(extraction(entry(slot_id="client", value="Acme"))),
            FakeResponse(
                extraction(entry(slot_id="objective", value="Grow revenue"))
            ),
        ])

        result = await service.extract_facts(
            [make_document("a.txt"), make_document("b.txt")], initial_slots()
        )

        self.assertEqual(
            {"client", "objective"}, {fact.slot_id for fact in result.facts}
        )
        self.assertEqual([], result.failures)
        self.assertEqual(
            ["fact_extraction", "fact_extraction"], client.task_types
        )

    async def test_one_unreadable_brief_does_not_take_the_others(self):
        service, _ = self.build([
            FakeResponse("", success=False, error="Claude exited with code 1"),
            FakeResponse(
                extraction(entry(slot_id="objective", value="Grow revenue"))
            ),
        ])

        result = await service.extract_facts(
            [make_document("a.txt"), make_document("b.txt")], initial_slots()
        )

        self.assertEqual(1, len(result.facts))
        self.assertEqual(1, len(result.failures))
        self.assertEqual("extraction", result.failures[0].stage)

    async def test_the_stage_reports_its_timing(self):
        service, _ = self.build([FakeResponse(extraction(entry()))])

        with capture_timing() as captured:
            await service.extract_facts([make_document()], initial_slots())

        stage = captured.of("stage", stage="extract_facts")[0]
        self.assertEqual(1, stage["documents"])
        self.assertEqual(1, stage["facts"])

        # Sanitization is broken out, because it is a local-model pass and the
        # extraction around it is a queued Claude call.
        self.assertIn("sanitize_ms", captured.of("extract_facts")[0])


class NoClientNameReachesClaude(unittest.IsolatedAsyncioTestCase):
    """The invariant the whole sanitization layer exists for, checked in the
    one place it can be: the prompt string itself."""

    async def test_the_brief_is_pseudonymised_before_it_is_sent(self):
        document = make_document("brief.txt")
        document.parsed.segments[0] = DocumentSegment(
            index=0,
            kind="block",
            locator="p. 1",
            text=f"{CLIENT} wants a CRM implementation.",
        )

        client = FakeClaudeClient([FakeResponse(extraction())])
        # The stub detector replaces the local model's judgement, which is not
        # what is being tested. That whatever it finds leaves the prompt is.
        service = ProposalService(
            client=client,
            sanitizer_model_server=FakeLocalModel(),
            detector=StubDetector(
                [Entity(text="Northwind", kind="client", source="stub")]
            ),
        )

        await service.extract_facts([document], initial_slots())

        self.assertTrue(client.prompts)
        for prompt in client.prompts:
            self.assertNotIn("Northwind", prompt)


if __name__ == "__main__":
    unittest.main()
