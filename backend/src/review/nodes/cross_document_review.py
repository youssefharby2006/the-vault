from __future__ import annotations

import logging

from langgraph.config import get_stream_writer

from review.model import CrossDocumentReview
from review.service import ReviewService
from review.state import ReviewState
from timing import log_timing, timed

log = logging.getLogger(__name__)


class CrossDocumentReviewNode:
    def __init__(self, review_service: ReviewService):
        self._review_service = review_service

    async def run(self, state: ReviewState) -> dict:
        analyses = state.get("analyses", [])
        document_reviews = state.get("document_reviews", [])
        research_results = state.get("research_results", [])

        # Cross-document reasoning only makes sense when at least
        # two documents were successfully analysed.
        if len(analyses) < 2:
            # Logged rather than silently skipped. A review with one readable
            # document has no comparison stage at all, and the log should say
            # that instead of leaving a gap someone reads as a lost line.
            log_timing(
                "stage",
                stage="cross_document_review",
                total_ms=0,
                analyses=len(analyses),
                status="skipped",
            )

            return {
                "cross_document_review": CrossDocumentReview(
                    findings=[],
                    new_information_needs=[],
                )
            }

        writer = get_stream_writer()

        writer({
            "event": "stage",
            "data": {
                "stage": "cross_document_review",
                "message": "Comparing documents",
            },
        })

        previous_cross_review = state.get("cross_document_review")

        cross_research_results = []

        if previous_cross_review is not None:
            cross_research_results = [
                result
                for result in research_results
                if result.need in previous_cross_review.new_information_needs
            ]
        # One Claude call over every analysis at once, so this is the stage
        # whose prompt grows fastest with the size of the upload. `attempt`
        # separates the first run from the one after cross-document research;
        # this is the only stage that can run twice.
        stage = timed(
            "stage",
            stage="cross_document_review",
            analyses=len(analyses),
            document_reviews=len(document_reviews),
            research_used=len(cross_research_results),
            attempt=1 if previous_cross_review is None else 2,
        )

        try:
            with stage as line:
                cross_document_review = (
                    await self._review_service.review_across_documents(
                        analyses,
                        document_reviews,
                        cross_research_results
                    )
                )
                line["findings"] = len(cross_document_review.findings)
                line["new_needs"] = len(
                    cross_document_review.new_information_needs
                )
        except Exception as error:
            # The per-document reviews are already done and are the bulk of the
            # value. Losing the comparison between documents is a gap in the
            # result, not a reason to throw away everything that succeeded.
            log.error(
                "cross-document review failed; returning per-document findings only",
                exc_info=error,
            )

            writer({
                "event": "stage",
                "data": {
                    "stage": "cross_document_review",
                    "message": "Document comparison unavailable",
                },
            })

            # An empty review rather than None: `route` reads this to decide
            # whether to research, and an empty one has no needs, so the graph
            # goes straight to the final stage instead of looping.
            return {
                "cross_document_review": CrossDocumentReview(
                    findings=[],
                    new_information_needs=[],
                ),
                "cross_document_error": str(error) or type(error).__name__,
            }

        writer({
            "event": "stage",
            "data": {
                "stage": "cross_document_review",
                "message": "Document comparison complete",
            },
        })

        return {
            "cross_document_review": cross_document_review,
        }