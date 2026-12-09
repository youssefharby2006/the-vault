import logging

from claude.service import ClaudeService
from orchestration.state import VaultState
from LLM.model import Evidence

log = logging.getLogger(__name__)


class ReviewExternalNode:
    def __init__(self, claude_service: ClaudeService):
        self._claude_service = claude_service

    async def run(self, state: VaultState):
        external_results = state.get("external_results", [])

        # Nothing came back, because the search is not configured or failed.
        # Reviewing nothing is a Claude call that returns nothing, so skip it.
        if not any(response.results for response in external_results):
            log.info("no external results to review; answering from internal evidence")
            return {"external_reviews": [], "evidence": []}

        try:
            reviews = await self._claude_service.review_external_evidence(
                question=state["contextualized_question"],
                missing_information=state["missing_information"],
                external_results=external_results,
            )
        except (ValueError, RuntimeError) as exc:
            # The review is the model reading public pages. A reply it could
            # not shape as JSON twice over, or a CLI that failed, means there
            # is no reliable external evidence, which is a shippable outcome
            # (FR-15): the answer goes on from the internal evidence, or says
            # honestly that there is not enough. It is not a reason to fail the
            # whole question, which is what an exception here did. The
            # message names the shape problem or the CLI error, never the
            # reply's text.
            log.warning(
                "external review failed, answering from internal evidence: %s: %s",
                type(exc).__name__, exc,
            )
            return {"external_reviews": [], "evidence": []}
        external_evidence = [
            Evidence(
                source="external",
                title=review.title,
                url=review.url,
                text=review.relevant_evidence,
            )
            for review in reviews
        ]
        return {
            "external_reviews": reviews,
            "evidence": external_evidence
        }
