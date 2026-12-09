"""The review pipeline end to end, with every outside service faked.

Covers the behaviour that is hard to see by reading: what the cross-document
stage produces, that the bounded research loop runs exactly once, that a failed
comparison does not take the per-document findings with it, and that real names
appear only in the final text and never in a prompt.

Nothing here spawns a Claude process, reaches Ollama, queries PostgreSQL or
touches the network.
"""

import json
import unittest

from documents.model import DocumentSegment, ParsedDocument
from generation.service import GenerationService
from LLM.model import GenerationResponse
from review.graph import build_review_graph
from review.model import DocumentProvenance, ReviewDocument
from review.research.service import ResearchResult
from review.service import ReviewService
from timing import set_trace
from timing_capture import capture_timing

SEGMENT_A = "doc_test000001:1"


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


def two_documents():
    return [make_document("budget_a.txt"), make_document("budget_b.txt")]


class FakeResponse:
    def __init__(self, text, success=True, error=None):
        self.text = text
        self.success = success
        self.error = error
        self.structured_data = None
        self.duration_seconds = 0.0


class TaskAwareClaudeClient:
    """Answers by task type, so one client serves the whole graph.

    Closer to reality than a queue: the graph calls Claude for analysis, for
    each document review and for the comparison, and concurrency reorders them,
    so a positional queue would hand back the wrong shape of JSON.
    """

    def __init__(self, by_task, cross_sequence=None):
        self.by_task = by_task
        self.cross_sequence = list(cross_sequence or [])
        self.task_types = []
        self.prompts = []
        self.cross_calls = 0

    async def run(self, request):
        self.task_types.append(request.task_type)
        self.prompts.append((request.task_type, request.prompt))

        if request.task_type == "cross_document_review" and self.cross_sequence:
            self.cross_calls += 1
            return self.cross_sequence.pop(0)

        return self.by_task[request.task_type]

    def stream(self, request):
        yield ""


class FakeLocalModel:
    """The on-machine sanitizer model. Returns scripted detections."""

    def __init__(self, payload='{"entities": []}'):
        self.payload = payload
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        return GenerationResponse(
            text=self.payload,
            model="fake-local",
            input_tokens=0,
            output_tokens=0,
            finish_reason="stop",
        )

    def stream(self, request):
        yield ""

    def health(self):
        return True


class FakeGenerationModel:
    def __init__(self, pieces=("review", " text")):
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


class FakeResearchService:
    def __init__(self, evidence_for=None):
        self.evidence_for = evidence_for or {}
        self.researched = []

    async def research(self, need):
        self.researched.append(need.question)
        return ResearchResult(
            need=need,
            evidence=self.evidence_for.get(need.question, []),
            searched_externally=False,
        )


ANALYSIS_JSON = json.dumps({
    "summary": "A short specification.",
    "items": [
        {"kind": "requirement", "text": "Budget is 20,000", "segment_index": 1}
    ],
    "information_needs": [
        {
            "question": "Does that tier allow it?",
            "why": "The document does not say.",
            "research_query": "does the tier allow it",
            "segment_index": 0,
        }
    ],
})


def review_json(summary="A finding"):
    # segment_ids is not optional: the parser refuses a finding with no
    # location, because a finding nobody can trace back to the document is
    # worse than no finding.
    return json.dumps({
        "findings": [{
            "category": "unsupported_claim",
            "severity": "medium",
            "status": "uncertain",
            "summary": summary,
            "recommendation": "Clarify it.",
            "segment_ids": [SEGMENT_A],
            "evidence_indices": [],
        }]
    })


def cross_json(summary, segment_ids, needs=None):
    return json.dumps({
        "findings": [{
            "category": "contradiction",
            "severity": "high",
            "status": "issue",
            "summary": summary,
            "recommendation": "Reconcile the two figures.",
            "segment_ids": segment_ids,
            "evidence_indices": [],
        }],
        "new_information_needs": needs or [],
    })


def build(client, research=None, local=None, generation=None):
    graph = build_review_graph(
        review_service=ReviewService(client=client),
        generation_service=GenerationService(generation or FakeGenerationModel()),
        sanitizer_model_server=local or FakeLocalModel(),
        research_service=research or FakeResearchService(),
    )
    return graph, client


async def run_graph(graph, documents):
    events, result = [], {}

    async for event in graph.astream(
        {"documents": documents, "failures": [], "analyses": []},
        stream_mode=["updates", "custom"],
        version="v2",
    ):
        if event["type"] == "custom":
            events.append(event["data"])
        elif event["type"] == "updates":
            for update in event["data"].values():
                if isinstance(update, dict):
                    result.update(update)

    return events, result


class CrossDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_contradiction_across_documents_and_no_extra_research(self):
        graph, client = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                cross_sequence=[
                    FakeResponse(cross_json(
                        "Budget is 20,000 in one document and 25,000 in another.",
                        [SEGMENT_A],
                    ))
                ],
            )
        )

        _, result = await run_graph(graph, two_documents())

        cross = result["cross_document_review"]
        self.assertEqual(len(cross.findings), 1)
        self.assertEqual(cross.findings[0].severity, "high")
        self.assertIn(SEGMENT_A, cross.findings[0].segment_ids)
        # Nothing new to check, so the bounded loop must not run at all.
        self.assertEqual(client.cross_calls, 1)
        self.assertNotIn("research_passes", result)

    async def test_a_new_cross_need_triggers_exactly_one_research_pass(self):
        research = FakeResearchService()
        need = {
            "question": "Do custom objects require Professional?",
            "why": "Neither document says.",
            "research_query": "hubspot custom objects tier requirement",
            # Singular, and validated against the real segments: a new question
            # still has to say where in the documents it came from.
            "segment_id": SEGMENT_A,
        }

        graph, client = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                # Both passes raise a need. The second one must be ignored, or
                # the graph would loop forever.
                cross_sequence=[
                    FakeResponse(cross_json("Dependency unclear", [SEGMENT_A], [need])),
                    FakeResponse(cross_json("Dependency unclear", [SEGMENT_A], [need])),
                ],
            ),
            research=research,
        )

        _, result = await run_graph(graph, two_documents())

        self.assertEqual(result["research_passes"], 1)
        self.assertEqual(client.cross_calls, 2)
        self.assertIn(
            "Do custom objects require Professional?", research.researched
        )
        # Merged, not replaced: the per-document results survive.
        self.assertGreater(len(result["research_results"]), 1)
        self.assertIn("final_review", result)

    async def test_cross_document_failure_keeps_the_per_document_findings(self):
        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json("Vague scope")),
                },
                cross_sequence=[
                    FakeResponse("", success=False, error="claude exploded"),
                    FakeResponse("", success=False, error="claude exploded"),
                ],
            )
        )

        _, result = await run_graph(graph, two_documents())

        # The comparison is lost. Everything else survives and is reported.
        self.assertEqual(len(result["document_reviews"]), 2)
        self.assertEqual(result["cross_document_review"].findings, [])
        self.assertIn("cross_document_error", result)
        self.assertIn("final_review", result)

    async def test_a_single_document_skips_cross_document_reasoning(self):
        graph, client = build(
            TaskAwareClaudeClient({
                "document_analysis": FakeResponse(ANALYSIS_JSON),
                "document_review": FakeResponse(review_json()),
            })
        )

        _, result = await run_graph(graph, [make_document("only.txt")])

        self.assertEqual(client.cross_calls, 0)
        self.assertNotIn("cross_document_review", client.task_types)
        self.assertIn("final_review", result)


class RestoreTests(unittest.IsolatedAsyncioTestCase):
    """Names come back at the very end, and never before."""

    CLIENT_DETECTED = '{"entities": [{"text": "Northwind", "kind": "client"}]}'

    async def test_the_graph_never_restores_a_name(self):
        """Restoration moved, and this is the invariant that moved with it.

        The final stage used to substitute names back while streaming. It
        cannot any more: its output is JSON, and a real client name containing
        a quote or a backslash would break the parse. So the graph now finishes
        entirely in placeholders and `_review_payload` restores once, at the
        boundary where nothing further is sent anywhere.

        The risk this replaces is real but different: before, a field that
        skipped the stream restore showed a placeholder to a person. Now every
        field is sanitized until the same single point, which is easier to
        check and is checked in test_review_payload.py.
        """
        generation = FakeGenerationModel(
            pieces=['{"executive_summary": "Client ', "[[CLI", 'ENT_1]] overspent."}']
        )

        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                cross_sequence=[FakeResponse(cross_json("x", [SEGMENT_A]))],
            ),
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=generation,
        )

        events, result = await run_graph(graph, two_documents())

        streamed = "".join(
            event["data"]["text"]
            for event in events
            if event["event"] == "token"
        )

        # The stream is a liveness signal now, forwarded exactly as the model
        # produced it: placeholders intact, and never rendered by the client.
        self.assertIn("[[CLIENT_1]]", streamed)
        self.assertNotIn("Northwind", streamed)

        # And the state the payload will restore from is sanitized too.
        self.assertNotIn("Northwind", result["final_review"])

    async def test_a_malformed_synthesis_still_produces_a_checklist(self):
        """The fallback, end to end.

        The model here returns prose where JSON was asked for, which is the
        most likely failure on a local 8B model. The review must still arrive
        with a usable checklist rather than an empty panel, because the
        checklist is what the feature is for.
        """
        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                cross_sequence=[FakeResponse(cross_json("x", [SEGMENT_A]))],
            ),
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=FakeGenerationModel(
                pieces=["This is prose, ", "not the JSON that was asked for."]
            ),
        )

        _, result = await run_graph(graph, two_documents())

        synthesis = result["review_synthesis"]

        self.assertEqual("derived", synthesis.source)
        self.assertTrue(synthesis.action_items)
        self.assertTrue(synthesis.executive_summary)
        # Every derived item still points at findings that exist.
        known = {
            finding.finding_id
            for review in result["document_reviews"]
            for finding in review.findings
        } | {
            finding.finding_id
            for finding in result["cross_document_review"].findings
        }
        for item in synthesis.action_items:
            self.assertTrue(item.finding_ids)
            for finding_id in item.finding_ids:
                self.assertIn(finding_id, known)

        # The model's text was not thrown away just because it was not JSON.
        self.assertIn("This is prose", synthesis.narrative)

    async def test_a_model_verdict_cannot_outrank_the_severity_counts(self):
        """The safeguard that matters most in this whole change.

        A readiness verdict is the one field a reader acts on without checking
        the findings underneath it. Summarisation drifts optimistic, so the
        counts win.
        """
        synthesis_json = json.dumps({
            "executive_summary": "Everything looks fine.",
            "readiness": "ready",
            "readiness_rationale": "Nothing serious was raised.",
            "action_items": [
                {
                    "title": "Resolve the contradiction",
                    "priority": "high",
                    "why_it_matters": "The documents disagree.",
                    "what_to_change": "Reconcile the two figures.",
                    "finding_ids": ["cross#0"],
                }
            ],
            "narrative": "A written review.",
        })

        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                # A critical cross-document finding, against a "ready" verdict.
                cross_sequence=[
                    FakeResponse(
                        json.dumps({
                            "findings": [{
                                "category": "contradiction",
                                "severity": "critical",
                                "status": "issue",
                                "summary": "The two budgets disagree.",
                                "recommendation": "Reconcile them.",
                                "segment_ids": [SEGMENT_A],
                                "evidence_indices": [],
                            }],
                            "new_information_needs": [],
                        })
                    )
                ],
            ),
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=FakeGenerationModel(pieces=[synthesis_json]),
        )

        _, result = await run_graph(graph, two_documents())

        synthesis = result["review_synthesis"]

        self.assertEqual("model", synthesis.source)
        # Asked for "ready", handed a critical finding, downgraded.
        self.assertEqual("not_ready", synthesis.readiness)
        self.assertEqual(1, len(synthesis.action_items))
        self.assertEqual(["cross#0"], synthesis.action_items[0].finding_ids)

    async def test_no_real_name_reaches_claude(self):
        """The document text in the analysis prompt must be pseudonymised.

        This is the invariant the whole sanitization layer exists for, and the
        only place it can be checked is the prompt string itself.
        """
        document = make_document("brief.txt")
        document.parsed.segments[0] = DocumentSegment(
            index=0,
            kind="block",
            locator="line 1",
            text="Northwind Traders signed the contract.",
        )

        client = TaskAwareClaudeClient(
            {
                "document_analysis": FakeResponse(ANALYSIS_JSON),
                "document_review": FakeResponse(review_json()),
            },
            cross_sequence=[FakeResponse(cross_json("x", [SEGMENT_A]))],
        )

        graph, _ = build(
            client,
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=FakeGenerationModel(pieces=["done"]),
        )

        await run_graph(graph, [document, make_document("other.txt")])

        analysis_prompts = [
            prompt
            for task_type, prompt in client.prompts
            if task_type == "document_analysis"
        ]
        self.assertTrue(analysis_prompts)

        for prompt in analysis_prompts:
            self.assertNotIn("Northwind", prompt)

        # Replaced, not merely deleted: the sentence must still be reviewable.
        self.assertTrue(
            any("[[CLIENT_" in prompt for prompt in analysis_prompts)
        )


class TimingCoversEveryStage(unittest.IsolatedAsyncioTestCase):
    """A real graph run, checked for the lines someone would read afterwards.

    The unit tests in test_timing.py prove the context managers work. This one
    proves they are actually wired into the graph, which is the failure mode
    that silently survives a refactor: instrumentation that compiles, passes
    its own tests, and is no longer called from anywhere.
    """

    CLIENT_DETECTED = '{"entities": [{"text": "Northwind", "kind": "client"}]}'

    async def test_every_stage_and_every_unit_of_work_is_timed(self):
        need = {
            "question": "Do custom objects require Professional?",
            "why": "Neither document says.",
            "research_query": "hubspot custom objects tier requirement",
            "segment_id": SEGMENT_A,
        }

        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                cross_sequence=[
                    FakeResponse(cross_json("Disagreement", [SEGMENT_A], [need])),
                    FakeResponse(cross_json("Disagreement", [SEGMENT_A])),
                ],
            ),
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=FakeGenerationModel(pieces=["a", "b"]),
        )

        with capture_timing() as captured:
            set_trace("pipeline1", "review")
            await run_graph(graph, two_documents())

        stages = captured.stages()

        # Every stage of the graph, including the one that only runs when the
        # comparison raises a new question.
        for stage in (
            "analyze_documents",
            "research_needs",
            "review_documents",
            "cross_document_review",
            "cross_research",
            "final_review",
        ):
            self.assertIn(stage, stages, f"{stage} produced no timing line")

        # The comparison runs twice around the bounded research loop, and both
        # passes are visible rather than only the last.
        cross = captured.of("stage", stage="cross_document_review")
        self.assertEqual([1, 2], [line["attempt"] for line in cross])

        # Two documents, so two of each unit of work.
        self.assertEqual(2, len(captured.of("document_analysis")))
        self.assertEqual(2, len(captured.of("sanitize_document")))
        self.assertEqual(2, len(captured.of("document_review")))

        # Two needs from the analyses, plus the one the comparison raised.
        self.assertEqual(3, len(captured.of("research_need")))

        analysis = captured.of("document_analysis")[0]
        self.assertEqual("ok", analysis["status"])
        # Sanitization is broken out, because it is a local-model pass and the
        # analysis around it is a queued Claude call.
        self.assertLessEqual(analysis["sanitize_ms"], analysis["total_ms"])

        # Everything joins back to the run that produced it.
        for line in captured.records:
            self.assertEqual("pipeline1", line["trace_id"])
            self.assertEqual("review", line["flow"])

    async def test_no_client_name_reaches_a_timing_line(self):
        """A timing line goes to a log file and to `docker compose logs`.

        FR-30 has no exception for telemetry, and the identifiers used here are
        content hashes and segment positions precisely so that it does not need
        one.
        """
        document = make_document("brief.txt")
        document.parsed.segments[0] = DocumentSegment(
            index=0,
            kind="block",
            locator="line 1",
            text="Northwind Traders signed the contract.",
        )

        graph, _ = build(
            TaskAwareClaudeClient(
                {
                    "document_analysis": FakeResponse(ANALYSIS_JSON),
                    "document_review": FakeResponse(review_json()),
                },
                cross_sequence=[FakeResponse(cross_json("x", [SEGMENT_A]))],
            ),
            local=FakeLocalModel(self.CLIENT_DETECTED),
            generation=FakeGenerationModel(pieces=["done"]),
        )

        with capture_timing() as captured:
            set_trace("pipeline2", "review")
            await run_graph(graph, [document, make_document("other.txt")])

        written = json.dumps(captured.records)

        self.assertTrue(captured.records)
        for forbidden in ("Northwind", "Traders", "brief.txt", "other.txt"):
            self.assertNotIn(forbidden, written)


if __name__ == "__main__":
    unittest.main()
