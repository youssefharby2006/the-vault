"""Intake, response validation and the review workflow.

Claude and the model server are faked, so nothing here spawns a process or
reaches the network. What is being checked is the wiring, the validation and
the failure policy, not the model's judgement.
"""

import io
import json
import unittest
import zipfile

from documents.model import DocumentSegment, ParsedDocument
from review.intake import IntakeError, collect_documents, document_id_for
from review.model import DocumentAnalysis, DocumentProvenance, ReviewDocument
from review.parser import ReviewParser
from review.service import ReviewService


def make_document(name="spec.txt", segments=2) -> ReviewDocument:
    return ReviewDocument(
        document_id="doc_test000001",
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
                    locator=f"line {index + 1}",
                    text=f"segment {index}",
                )
                for index in range(segments)
            ],
        ),
    )


class FakeClaudeClient:
    """Returns a scripted response per call, matching ClaudeClient's contract."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.task_types = []

    async def run(self, request):
        self.calls += 1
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


class FakeModelServer:
    def __init__(self, pieces=("digest ", "text")):
        self.pieces = list(pieces)
        self.calls = 0
        self.last_messages = None

    def generate(self, request):
        raise AssertionError("the reviewer streams; generate must not be used")

    def stream(self, request):
        self.calls += 1
        self.last_messages = request.messages
        yield from self.pieces

    def health(self):
        return True


ANALYSIS_JSON = json.dumps(
    {
        "summary": "A short specification.",
        "items": [
            {"kind": "requirement", "text": "Must sync stages", "segment_index": 1}
        ],
        "information_needs": [
            {
                "question": "Does that tier allow it?",
                "why": "The document does not say.",
                "research_query": "does the tier allow it",
                "segment_index": 0,
            }
        ],
    }
)


class ReviewParserTests(unittest.TestCase):
    def setUp(self):
        self.parser = ReviewParser()
        self.document = make_document()

    def test_valid_analysis_resolves_anchors(self):
        analysis = self.parser.parse_document_analysis(
            ANALYSIS_JSON, self.document
        )

        self.assertEqual(analysis.document_id, "doc_test000001")
        self.assertEqual(analysis.items[0].segment_id, "doc_test000001:1")
        self.assertEqual(analysis.items[0].locator, "line 2")
        self.assertEqual(analysis.information_needs[0].locator, "line 1")

    def test_segment_index_outside_the_document_is_rejected(self):
        payload = json.dumps(
            {
                "summary": "s",
                "items": [{"kind": "claim", "text": "t", "segment_index": 9}],
                "information_needs": [],
            }
        )
        with self.assertRaises(ValueError):
            self.parser.parse_document_analysis(payload, self.document)

    def test_boolean_is_not_accepted_as_a_segment_index(self):
        payload = json.dumps(
            {
                "summary": "s",
                "items": [{"kind": "claim", "text": "t", "segment_index": True}],
                "information_needs": [],
            }
        )
        with self.assertRaises(ValueError):
            self.parser.parse_document_analysis(payload, self.document)

    def test_null_segment_index_is_allowed(self):
        payload = json.dumps(
            {
                "summary": "s",
                "items": [{"kind": "claim", "text": "t", "segment_index": None}],
                "information_needs": [],
            }
        )
        analysis = self.parser.parse_document_analysis(payload, self.document)
        self.assertIsNone(analysis.items[0].segment_id)

    def test_missing_summary_is_rejected(self):
        payload = json.dumps({"items": [], "information_needs": []})
        with self.assertRaises(ValueError):
            self.parser.parse_document_analysis(payload, self.document)

    def test_invalid_json_is_rejected(self):
        with self.assertRaises(ValueError):
            self.parser.parse_document_analysis("not json", self.document)


class ReviewServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_response_is_retried_once_then_succeeds(self):
        client = FakeClaudeClient(
            [FakeResponse("not json"), FakeResponse(ANALYSIS_JSON)]
        )
        service = ReviewService(client=client)

        analysis = await service.analyze_document(make_document(), prompt='p')

        self.assertEqual(client.calls, 2)
        self.assertEqual(analysis.summary, "A short specification.")

    async def test_task_type_is_document_analysis(self):
        client = FakeClaudeClient([FakeResponse(ANALYSIS_JSON)])
        await ReviewService(client=client).analyze_document(make_document(), prompt='p')
        self.assertEqual(client.task_types, ["document_analysis"])

    async def test_failed_process_raises_without_a_second_attempt(self):
        client = FakeClaudeClient(
            [FakeResponse("", success=False, error="claude missing")]
        )
        with self.assertRaises(RuntimeError):
            await ReviewService(client=client).analyze_document(make_document(), prompt='p')
        self.assertEqual(client.calls, 1)

    async def test_persistently_malformed_response_raises(self):
        client = FakeClaudeClient(
            [FakeResponse("not json"), FakeResponse("still not json")]
        )
        with self.assertRaises(ValueError):
            await ReviewService(client=client).analyze_document(make_document(), prompt='p')
        self.assertEqual(client.calls, 2)


class IntakeTests(unittest.TestCase):
    def test_document_id_is_stable_and_content_addressed(self):
        first = document_id_for("a.txt", b"same bytes")
        second = document_id_for("a.txt", b"same bytes")
        other_path = document_id_for("b.txt", b"same bytes")

        self.assertEqual(first, second)
        # Same bytes reached by a different route stays a different document,
        # because its provenance differs and a finding must say which one.
        self.assertNotEqual(first, other_path)

    def test_archive_members_keep_provenance(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("docs/spec.txt", b"a requirement")

        documents, failures = collect_documents(
            [("bundle.zip", buffer.getvalue())]
        )

        self.assertEqual(failures, [])
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].provenance.origin, "archive")
        self.assertEqual(documents[0].provenance.archive_name, "bundle.zip")
        self.assertEqual(documents[0].provenance.internal_path, "docs/spec.txt")

    def test_one_bad_file_does_not_stop_the_others(self):
        documents, failures = collect_documents(
            [
                ("good.txt", b"real content"),
                ("bad.exe", b"not supported"),
                ("empty.txt", b"   "),
            ]
        )

        self.assertEqual([document.name for document in documents], ["good.txt"])
        self.assertEqual(
            sorted((failure.name, failure.stage) for failure in failures),
            [("bad.exe", "parse"), ("empty.txt", "parse")],
        )

    def test_no_readable_document_fails_the_request(self):
        with self.assertRaises(IntakeError):
            collect_documents([("bad.exe", b"x")])

    def test_no_files_fails_the_request(self):
        with self.assertRaises(IntakeError):
            collect_documents([])

    def test_a_broken_archive_is_reported_not_raised(self):
        documents, failures = collect_documents(
            [("good.txt", b"content"), ("broken.zip", b"not a zip")]
        )

        self.assertEqual(len(documents), 1)
        self.assertEqual(failures[0].stage, "archive")

    def test_arbitrary_document_count_is_supported(self):
        uploads = [(f"file{i}.txt", f"content {i}".encode()) for i in range(12)]
        documents, failures = collect_documents(uploads)

        self.assertEqual(len(documents), 12)
        self.assertEqual(failures, [])
        # Identity must be per document, never per position.
        self.assertEqual(
            len({document.document_id for document in documents}), 12
        )


async def collect_review(graph, state):
    events = []
    result = {}

    async for event in graph.astream(
        state, stream_mode=["updates", "custom"], version="v2"
    ):
        if event["type"] == "custom":
            events.append(event["data"])
        elif event["type"] == "updates":
            for update in event["data"].values():
                if isinstance(update, dict):
                    result.update(update)

    return events, result


class AnalysisShapeTests(unittest.TestCase):
    def test_analysis_carries_the_document_identity(self):
        analysis = DocumentAnalysis(
            document_id="doc_x", document_name="a.txt", summary="s"
        )
        self.assertEqual(analysis.items, [])
        self.assertEqual(analysis.information_needs, [])


if __name__ == "__main__":
    unittest.main()
