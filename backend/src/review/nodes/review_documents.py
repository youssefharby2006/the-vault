from __future__ import annotations

import asyncio
import logging
import time

from langgraph.config import get_stream_writer

from review.model import DocumentReview, DocumentFailure
from review.service import ReviewService
from review.state import ReviewState
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)


class ReviewDocumentsNode:
    def __init__(self, review_service: ReviewService):
        self._review_service = review_service

    async def run(self, state: ReviewState) -> dict:
        documents = state.get("documents", [])
        analyses = state.get("analyses", [])
        research_results = state.get("research_results", [])
        failures = list(state.get("failures", []))
        documents_by_id = {
            document.document_id: document
            for document in documents
        }

        if not analyses:
            return {
                "document_reviews": [],
                "failures": failures,
            }

        writer = get_stream_writer()

        writer({
            "event": "stage",
            "data": {
                "stage": "reviewing_documents",
                "message": (
                    f"Reviewing {len(analyses)} document"
                    f"{'' if len(analyses) == 1 else 's'}"
                ),
            },
        })

        completed = 0

        async def review_one(analysis):
            nonlocal completed

            related_research = [
                result
                for result in research_results
                if result.need in analysis.information_needs
            ]

            try:
                with timed(
                    "document_review",
                    document_id=analysis.document_id,
                    information_needs=len(analysis.information_needs),
                    research_used=len(related_research),
                ) as line:
                    review = await self._review_service.review_document(
                        analysis,
                        related_research,
                    )
                    line["findings"] = len(review.findings)
                    return review
            finally:
                completed += 1

                writer({
                    "event": "stage",
                    "data": {
                        "stage": "reviewing_documents",
                        "message": (
                            f"Reviewed {completed} of {len(analyses)} "
                            "documents"
                        ),
                    },
                })

        stage_started = time.perf_counter()

        results = await asyncio.gather(
            *(review_one(analysis) for analysis in analyses),
            return_exceptions=True,
        )

        document_reviews: list[DocumentReview] = []

        for analysis, result in zip(analyses, results):
            if isinstance(result, BaseException):
                log.error(
                    "document review failed (%s)",
                    analysis.document_id,
                    exc_info=(
                        type(result),
                        result,
                        result.__traceback__,
                    ),
                )

                document = documents_by_id.get(
                    analysis.document_id
                )

                failures.append(
                    DocumentFailure(
                        name=(
                            document.name
                            if document is not None
                            else analysis.document_name
                        ),
                        stage="review",
                        error=str(result),
                        document_id=analysis.document_id,
                        provenance=(
                            document.provenance
                            if document is not None
                            else None
                        ),
                    )
                )
                continue

            document_reviews.append(result)

        log_timing(
            "stage",
            stage="review_documents",
            total_ms=elapsed_ms(stage_started),
            analyses=len(analyses),
            reviewed=len(document_reviews),
            failed=len(analyses) - len(document_reviews),
            findings=sum(len(review.findings) for review in document_reviews),
            status="ok",
        )

        return {
            "document_reviews": document_reviews,
            "failures": failures,
        }