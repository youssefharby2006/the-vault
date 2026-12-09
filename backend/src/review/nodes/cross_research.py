from __future__ import annotations

import asyncio
import logging
import time

from langgraph.config import get_stream_writer

from review.research.service import ResearchResult, ResearchService
from review.state import ReviewState
from timing import elapsed_ms, log_timing, timed

log = logging.getLogger(__name__)


class CrossNeedsResearch:
    def __init__(self, research_service: ResearchService):
        self._research_service = research_service

    async def run(self, state: ReviewState) -> dict:
        cross_review = state.get("cross_document_review")
        existing_results = list(
            state.get("research_results", [])
        )

        if cross_review is None:
            return {
                "research_results": existing_results,
            }

        needs = [
            need
            for need in cross_review.new_information_needs
            if need.research_query is not None
        ]

        if not needs:
            return {
                "research_results": existing_results,
            }

        writer = get_stream_writer()

        writer({
            "event": "stage",
            "data": {
                "stage": "cross_document_research",
                "message": (
                    f"Researching {len(needs)} new cross-document need"
                    f"{'' if len(needs) == 1 else 's'}"
                ),
            },
        })

        completed = 0

        async def research_one(need):
            nonlocal completed

            try:
                with timed(
                    "research_need",
                    segment_id=need.segment_id,
                    researchable=True,
                    origin="cross_document",
                ) as line:
                    result = await self._research_service.research(need)
                    line["evidence"] = len(result.evidence)
                    line["searched_externally"] = result.searched_externally
                    return result
            finally:
                completed += 1

                writer({
                    "event": "stage",
                    "data": {
                        "stage": "cross_document_research",
                        "message": (
                            f"Checked {completed} of {len(needs)} "
                            "new information needs"
                        ),
                    },
                })

        stage_started = time.perf_counter()

        results = await asyncio.gather(
            *(research_one(need) for need in needs),
            return_exceptions=True,
        )

        new_results: list[ResearchResult] = []

        for need, result in zip(needs, results):
            if isinstance(result, BaseException):
                log.error(
                    "cross-document research failed",
                    exc_info=(
                        type(result),
                        result,
                        result.__traceback__,
                    ),
                )

                new_results.append(
                    ResearchResult(need=need)
                )
                continue

            new_results.append(result)

        log_timing(
            "stage",
            stage="cross_research",
            total_ms=elapsed_ms(stage_started),
            needs=len(needs),
            settled=sum(1 for item in new_results if item.evidence),
            external=sum(1 for item in new_results if item.searched_externally),
            status="ok",
        )

        return {
            "research_results": [
                *existing_results,
                *new_results,
            ],
            "research_passes": 1,
        }