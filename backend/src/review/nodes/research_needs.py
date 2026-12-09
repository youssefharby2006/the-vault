from __future__ import annotations

import asyncio
import logging
import time

from langgraph.config import get_stream_writer

from review.research.service import ResearchResult, ResearchService
from review.state import ReviewState
from timing import elapsed_ms, log_timing, timed


log = logging.getLogger(__name__)


class ResearchNeedsNode:
    def __init__(
        self,
        research_service: ResearchService,
    ):
        self._research_service = research_service

    async def run(self, state: ReviewState) -> dict:
        analyses = state.get("analyses", [])

        needs = [
            need
            for analysis in analyses
            for need in analysis.information_needs
        ]

        if not needs:
            return {
                "research_results": [],
            }

        writer = get_stream_writer()

        writer({
            "event": "stage",
            "data": {
                "stage": "researching",
                "message": (
                    f"Checking {len(needs)} information need"
                    f"{'' if len(needs) == 1 else 's'}"
                ),
            },
        })

        completed = 0

        async def research_one(need):
            nonlocal completed

            try:
                # The need is named by its segment id, never by its question.
                # A question quotes the document it came from.
                with timed(
                    "research_need",
                    segment_id=need.segment_id,
                    researchable=need.research_query is not None,
                    origin="document",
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
                        "stage": "researching",
                        "message": (
                            f"Checked {completed} of {len(needs)} "
                            "information needs"
                        ),
                    },
                })

        stage_started = time.perf_counter()

        results = await asyncio.gather(
            *(research_one(need) for need in needs),
            return_exceptions=True,
        )

        research_results: list[ResearchResult] = []

        for need, result in zip(needs, results):
            if isinstance(result, BaseException):
                log.error(
                    "research failed for an information need",
                    exc_info=(
                        type(result),
                        result,
                        result.__traceback__,
                    ),
                )

                research_results.append(
                    ResearchResult(
                        need=need,
                    )
                )

                continue

            research_results.append(result)

        log_timing(
            "stage",
            stage="research_needs",
            total_ms=elapsed_ms(stage_started),
            needs=len(needs),
            settled=sum(1 for item in research_results if item.evidence),
            external=sum(
                1 for item in research_results if item.searched_externally
            ),
            status="ok",
        )

        return {
            "research_results": research_results,
        }