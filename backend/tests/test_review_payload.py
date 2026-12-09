"""What the `done` payload of /api/review is allowed to contain.

The review reasons in placeholders from the first stage to the last, so every
string that reaches this payload has been through substitution and has to be
put back before a person sees it. Missing one is not a cosmetic bug: the
symptom this file exists to prevent was a finding whose location read
`[[PROJECT_1]]!G4`, which points at nothing the reader can open.

Nothing here spawns a Claude process, reaches Ollama or touches the network.
"""

import re
import unittest

from api import _review_payload
from documents.model import DocumentSegment, ParsedDocument
from review.model import (
    CrossDocumentReview,
    DocumentAnalysis,
    DocumentFailure,
    DocumentProvenance,
    DocumentReview,
    ExtractedItem,
    InformationNeed,
    ActionItem,
    ReviewDocument,
    ReviewFinding,
    ReviewSynthesis,
)
from sanitize.model import Entity
from sanitize.registry import EntityRegistry
from sanitize.service import SanitizationService

# Any placeholder shape, so a prefix added to KIND_PREFIXES later is caught
# without this file being edited.
PLACEHOLDER = re.compile(r"\[\[[A-Z]+_\d+\]\]")

SHEET = "GPI Quote"
CLIENT = "Northwind Traders"
DOCUMENT_ID = "doc_test000001"


class StubDetector:
    """The semantic layer, held still.

    The local model's judgement is not what these tests are about; what is
    being checked is that whatever it finds comes back out again.
    """

    def __init__(self, entities):
        self._entities = entities

    def detect(self, text):
        return [entity for entity in self._entities if entity.text in text]


def make_registry():
    """A registry holding the two names used throughout this file."""
    registry = EntityRegistry()
    registry.register(
        [
            Entity(text=SHEET, kind="project", source="stub"),
            Entity(text=CLIENT, kind="client", source="stub"),
        ]
    )
    return registry


def placeholder_for(registry, text):
    """The placeholder form of `text`.

    Read out of the registry rather than written literally, so this file cannot
    drift from the real placeholder shape.
    """
    key = Entity(text=text, kind="project", source="test").key
    placeholder = registry.mapping_for(key)
    assert placeholder is not None, f"{text!r} was never registered"
    return placeholder


def walk(value, path="payload"):
    """Every string in the payload, with the path that reaches it."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk(item, f"{path}[{index}]")
    elif isinstance(value, str):
        yield path, value


def build_payload(registry):
    """A payload shaped the way the graph leaves one, in placeholder form."""
    sheet = placeholder_for(registry, SHEET)
    client = placeholder_for(registry, CLIENT)

    document = ReviewDocument(
        document_id=DOCUMENT_ID,
        provenance=DocumentProvenance(origin="upload", internal_path="quote.xlsx"),
        parsed=ParsedDocument(
            name="quote.xlsx",
            file_type="xlsx",
            content="body",
            metadata={},
            segments=[
                DocumentSegment(
                    index=0,
                    kind="cell",
                    locator=f"{sheet}!G4",
                    text="=F4*I4",
                )
            ],
        ),
    )

    analysis = DocumentAnalysis(
        document_id=DOCUMENT_ID,
        document_name=f"{client} quote.xlsx",
        summary=f"A quote issued to {client}.",
        items=[
            ExtractedItem(
                kind="pricing",
                text=f"Tier hours for {client}",
                segment_index=0,
                segment_id=f"{DOCUMENT_ID}:0",
                locator=f"{sheet}!G4",
            )
        ],
        information_needs=[
            InformationNeed(
                question=f"Does {client} have an agreed rate card?",
                why="The sheet quotes hours but no rate.",
                research_query=None,
                segment_index=0,
                segment_id=f"{DOCUMENT_ID}:0",
                locator=f"{sheet}!G4",
            )
        ],
    )

    review = DocumentReview(
        document_id=DOCUMENT_ID,
        document_name=f"{client} quote.xlsx",
        findings=[
            ReviewFinding(
                category="cost",
                severity="critical",
                status="issue",
                summary="The quote contains no monetary amounts.",
                recommendation=f"Add a rate card before it goes to {client}.",
                segment_ids=[f"{DOCUMENT_ID}:0"],
                finding_id=f"{DOCUMENT_ID}#0",
            )
        ],
    )

    cross = CrossDocumentReview(
        findings=[
            ReviewFinding(
                category="consistency",
                severity="high",
                status="contested",
                summary=f"The two files disagree about the scope for {client}.",
                recommendation=None,
                segment_ids=[f"{DOCUMENT_ID}:0"],
                finding_id="cross#0",
            )
        ],
        new_information_needs=[
            InformationNeed(
                question="Which scope is current?",
                why="Both files are undated.",
                research_query=None,
                segment_index=0,
                segment_id=f"{DOCUMENT_ID}:0",
                locator=f"{sheet}!G4",
            )
        ],
    )

    failure = DocumentFailure(
        name="notes.docx",
        stage="analysis",
        error=f"The model could not read the section about {client}.",
        document_id="doc_test000002",
        provenance=DocumentProvenance(origin="upload", internal_path="notes.docx"),
    )

    synthesis = ReviewSynthesis(
        executive_summary=f"A quote for {client} with no prices in it.",
        readiness="not_ready",
        readiness_rationale=f"{client} cannot accept an offer with no total.",
        action_items=[
            ActionItem(
                action_id="action#0",
                title="Complete the pricing structure",
                priority="critical",
                why_it_matters=f"{client} cannot evaluate a commercial offer.",
                what_to_change=f"Add a rate card before sending to {client}.",
                finding_ids=[f"{DOCUMENT_ID}#0", "cross#0"],
                document_ids=[DOCUMENT_ID],
            )
        ],
        narrative=f"The written review of the {client} quote.",
        source="model",
    )

    return _review_payload(
        [document],
        [analysis],
        [review],
        cross,
        [failure],
        synthesis.narrative,
        synthesis,
        registry,
        1234,
    )


class ReviewPayloadRestoresNames(unittest.TestCase):
    def test_locators_carry_the_real_worksheet_name(self):
        """The regression. `[[PROJECT_1]]!G4` is not a location."""
        registry = make_registry()
        payload = build_payload(registry)

        locators = [
            payload["analyses"][0]["items"][0]["locator"],
            payload["analyses"][0]["information_needs"][0]["locator"],
            payload["cross_document_review"]["new_information_needs"][0]["locator"],
        ]

        for locator in locators:
            self.assertEqual(f"{SHEET}!G4", locator)

    def test_no_placeholder_survives_anywhere_in_the_payload(self):
        """The guard. Every string, not the three this bug happened to hit."""
        registry = make_registry()
        payload = build_payload(registry)

        leaked = [
            (path, value)
            for path, value in walk(payload)
            if PLACEHOLDER.search(value)
        ]

        self.assertEqual([], leaked, f"unrestored placeholders at {leaked}")

    def test_prose_fields_carry_the_real_client_name(self):
        registry = make_registry()
        payload = build_payload(registry)

        self.assertIn(CLIENT, payload["analyses"][0]["summary"])
        self.assertIn(
            CLIENT,
            payload["document_reviews"][0]["findings"][0]["recommendation"],
        )
        self.assertIn(
            CLIENT, payload["cross_document_review"]["findings"][0]["summary"]
        )
        self.assertIn(CLIENT, payload["failures"][0]["error"])

    def test_backend_minted_identifiers_are_left_alone(self):
        """Restoring is for document text. Ids are not document text."""
        registry = make_registry()
        payload = build_payload(registry)

        self.assertEqual(DOCUMENT_ID, payload["documents"][0]["document_id"])
        self.assertEqual(
            f"{DOCUMENT_ID}:0",
            payload["analyses"][0]["items"][0]["segment_id"],
        )
        self.assertEqual(
            [f"{DOCUMENT_ID}:0"],
            payload["document_reviews"][0]["findings"][0]["segment_ids"],
        )
        self.assertEqual(
            "critical", payload["document_reviews"][0]["findings"][0]["severity"]
        )

    def test_payload_without_a_registry_is_unchanged(self):
        """A review that never sanitized anything still renders."""
        payload = _review_payload([], [], [], None, [], "", None, None, 0)

        self.assertEqual([], payload["documents"])
        self.assertIsNone(payload["cross_document_review"])


class LocatorsAreActuallySanitized(unittest.TestCase):
    """Proves the placeholder in the tests above is not invented by the tests.

    Without this, the payload tests would still pass if `sanitize_document`
    stopped touching locators, and the pair of them would be describing a
    problem that no longer exists.
    """

    def test_sanitize_document_replaces_the_worksheet_name_in_the_locator(self):
        registry = EntityRegistry()
        service = SanitizationService(
            model_server=None,
            registry=registry,
            detector=StubDetector(
                [Entity(text=SHEET, kind="project", source="stub")]
            ),
        )

        document = ReviewDocument(
            document_id=DOCUMENT_ID,
            provenance=DocumentProvenance(
                origin="upload", internal_path="quote.xlsx"
            ),
            parsed=ParsedDocument(
                name="quote.xlsx",
                file_type="xlsx",
                content=f"{SHEET} totals",
                metadata={},
                segments=[
                    DocumentSegment(
                        index=0,
                        kind="cell",
                        locator=f"{SHEET}!G4",
                        text="=F4*I4",
                    )
                ],
            ),
        )

        cleaned = service.sanitize_document(document)
        locator = cleaned.parsed.segments[0].locator

        self.assertNotIn(SHEET, locator)
        self.assertTrue(PLACEHOLDER.search(locator), locator)
        # And the round trip closes.
        self.assertEqual(f"{SHEET}!G4", registry.restore(locator))


if __name__ == "__main__":
    unittest.main()
