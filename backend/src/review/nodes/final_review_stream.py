"""Assemble the final review: the summary, the verdict and the checklist.

The last stage, and the only one whose output a person reads directly. It
consumes what the earlier stages grounded - per-document findings,
cross-document findings, and the questions research could not settle - and
reorganises them. It does not review anything itself, which is why it goes
through GenerationService rather than the Claude client: this is synthesis over
findings, not reasoning over documents.

Three properties this node is responsible for.

**It produces structure, not prose.** A stack of fifty findings is a report
about a review rather than a usable one. What comes out of here is an executive
summary, a readiness verdict and a grouped action checklist, each item pointing
at the findings it stands for by id. The written narrative is still produced,
as one field among several, for the reader who wants it.

**It cannot invent.** Action items reference findings by `finding_id`, and the
parser drops any reference that does not resolve. An item with no surviving
reference is dropped with it. The readiness verdict is then clamped against the
severity counts, so a model that has been handed four critical findings cannot
answer "ready".

**Placeholders survive it.** Everything upstream reasons in terms of
[[CLIENT_1]], and so does this stage. Restoration happens once, in the API
payload, which is the last point before the text reaches a person and the first
point at which no further model or search call will see it. That is also why
the JSON is parsed before any restoration: a real client name containing a
quote or a backslash would break the parse if it were substituted in first.
"""

from __future__ import annotations

import logging
import time

from langgraph.config import get_stream_writer

from generation.service import GenerationService
from LLM.model import Message
from review.model import (
    CrossDocumentReview,
    DocumentReview,
    ReviewFinding,
    ReviewSynthesis,
    clamp_readiness,
)
from review.parser import ReviewParser
from review.prompts import (
    FINAL_REVIEW_SYSTEM_MESSAGE,
    build_final_review_prompt,
)
from review.state import ReviewState
from review.synthesis import derive_synthesis
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)

NOTHING_REVIEWED = (
    "No document in this upload could be read and reviewed, so there is "
    "nothing to report."
)


class FinalReviewStreamNode:
    def __init__(
        self,
        generation_service: GenerationService,
        parser: ReviewParser | None = None,
    ):
        self._generation_service = generation_service
        self._parser = parser or ReviewParser()

    def run(self, state: ReviewState) -> dict[str, object]:
        writer = get_stream_writer()

        document_reviews = state.get("document_reviews", [])
        cross_review = state.get("cross_document_review")
        research_results = state.get("research_results", [])
        failures = state.get("failures", [])

        writer({
            "event": "stage",
            "data": {
                "stage": "final_review",
                "message": "Writing the review",
            },
        })

        findings = _all_findings(document_reviews, cross_review)

        if not document_reviews and cross_review is None:
            log_timing(
                "stage", stage="final_review", total_ms=0, status="skipped"
            )
            return {
                "final_review": NOTHING_REVIEWED,
                "review_synthesis": ReviewSynthesis(
                    executive_summary=NOTHING_REVIEWED,
                    readiness="blocked",
                    readiness_rationale=(
                        "Nothing was read, so no judgement about these "
                        "documents is available."
                    ),
                    source="derived",
                ),
            }

        messages = [
            Message(role="system", content=FINAL_REVIEW_SYSTEM_MESSAGE),
            Message(
                role="user",
                content=build_final_review_prompt(
                    document_reviews,
                    cross_review,
                    research_results,
                    failures,
                    state.get("cross_document_error"),
                ),
            ),
        ]

        started = time.perf_counter()
        first_piece = True
        pieces: list[str] = []

        # The tokens are a liveness signal, not the answer, and the client
        # counts them rather than rendering them. They are forwarded exactly as
        # the model produced them: still sanitized, and still JSON. Restoring
        # names here would corrupt the parse below, and rendering raw JSON was
        # never the plan.
        with timed(
            "stage",
            stage="final_review",
            prompt_chars=sum(len(message.content) for message in messages),
            document_reviews=len(document_reviews),
            findings=len(findings),
        ) as line:
            for piece in self._generation_service.stream_messages(messages):
                if first_piece:
                    first_piece = False
                    line["ttft_ms"] = elapsed_ms(started)

                pieces.append(piece)
                writer({"event": "token", "data": {"text": piece}})

            raw = "".join(pieces)
            synthesis = self._synthesize(raw, findings, document_reviews)

            line["chars"] = len(raw)
            line["synthesis"] = synthesis.source
            line["action_items"] = len(synthesis.action_items)

        return {
            # Kept as its own key so nothing downstream that reads the written
            # review has to know the synthesis exists.
            "final_review": synthesis.narrative,
            "review_synthesis": synthesis,
        }

    def _synthesize(
        self,
        raw: str,
        findings: list[ReviewFinding],
        document_reviews: list[DocumentReview],
    ) -> ReviewSynthesis:
        """Validate the model's synthesis, or build one from the findings.

        No retry. A second call would double the slowest stage in the review to
        improve wording, and the derived checklist below is built from findings
        that are already grounded, so the failure costs phrasing rather than
        content. `source` records which one the reader is looking at.
        """
        names = {
            review.document_id: review.document_name
            for review in document_reviews
        }

        try:
            synthesis = self._parser.parse_final_review(raw, findings)
        except ValueError as error:
            log.warning(
                "final review synthesis could not be validated (%s); "
                "deriving the checklist from the findings instead",
                type(error).__name__,
            )
            return derive_synthesis(
                findings,
                document_names=names,
                # The model's text is kept even when its structure was
                # rejected. It is often readable prose that simply was not
                # valid JSON, and discarding it would lose the only written
                # account of the review.
                narrative=raw.strip(),
            )

        # The verdict is the one field a reader acts on without checking, so it
        # is the one field that is not taken on trust.
        clamped = clamp_readiness(synthesis.readiness, findings)

        if clamped != synthesis.readiness:
            log.warning(
                "readiness downgraded from %s to %s by the severity counts",
                synthesis.readiness,
                clamped,
            )
            return ReviewSynthesis(
                executive_summary=synthesis.executive_summary,
                readiness=clamped,
                readiness_rationale=synthesis.readiness_rationale,
                action_items=synthesis.action_items,
                narrative=synthesis.narrative,
                source="model",
            )

        return synthesis


def _all_findings(
    document_reviews: list[DocumentReview],
    cross_review: CrossDocumentReview | None,
) -> list[ReviewFinding]:
    """Every finding in the review, cross-document ones first.

    Order matters here only in that it is the order the synthesis prompt sees,
    and the comparison findings are the ones no single file could reveal.
    """
    findings: list[ReviewFinding] = []

    if cross_review is not None:
        findings.extend(cross_review.findings)

    for review in document_reviews:
        findings.extend(review.findings)

    return findings

