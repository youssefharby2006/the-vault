import asyncio
import logging

from langgraph.config import get_stream_writer

from orchestration.state import VaultState
from tools.external_search import ExternalSearch
from tools.model import ExternalSearchResponse

log = logging.getLogger(__name__)


class ExternalSearchNode:
    """Run one public search per missing piece of information.

    A search that fails costs that search, not the question. The internal
    evidence already gathered is still worth an answer, and when there is none
    the answer is the honest "not enough evidence" that FR-15 asks for, not an
    error. Before this, one failed request to the search provider (rate limit,
    outage, no network, no key) failed the whole question with "Unable to
    answer right now", even when the Vault held a usable answer.

    A failed query still yields a response, with no results, so every query
    asked has an entry and the review step sees nothing to review.

    Each failed search already writes its own timing line with the error class
    (see ExternalSearch.search), so this only adds the count.
    """

    def __init__(self, external_search: ExternalSearch):
        self._external_search = external_search

    async def run(
        self,
        state: VaultState,
    ) -> dict[str, list[ExternalSearchResponse]]:
        queries = state.get("missing_information", [])

        outcomes = await asyncio.gather(
            *(
                asyncio.to_thread(self._external_search.search, query)
                for query in queries
            ),
            return_exceptions=True,
        )

        responses: list[ExternalSearchResponse] = []
        failures: list[Exception] = []

        for query, outcome in zip(queries, outcomes):
            if isinstance(outcome, Exception):
                failures.append(outcome)
                responses.append(ExternalSearchResponse(query=query, results=[]))
            elif isinstance(outcome, BaseException):
                # Cancellation, or the process being asked to stop. Not a
                # failed search, and swallowing it would keep a question
                # running after the reader has gone.
                raise outcome
            else:
                responses.append(outcome)

        if failures:
            # Error classes only. The queries are derived from the user's
            # question and do not belong in a log line.
            log.warning(
                "external search failed for %d of %d queries (%s)",
                len(failures),
                len(queries),
                ", ".join(sorted({type(error).__name__ for error in failures})),
            )
            self._announce(all_failed=len(failures) == len(queries))

        return {"external_results": responses}

    @staticmethod
    def _announce(*, all_failed: bool) -> None:
        # Said while it happens, so an answer drawn only from internal sources
        # does not look like the web was consulted and found nothing.
        try:
            writer = get_stream_writer()
        except RuntimeError:
            # Outside a graph run (a direct call, a test): there is no stream
            # to tell, and the answer must not fail for want of one.
            return
        writer({
            "event": "stage",
            "data": (
                {
                    "stage": "external_unavailable",
                    "message": "Web search is unavailable. Answering from what the Vault holds.",
                }
                if all_failed
                else {
                    "stage": "external_partial",
                    "message": "Some web searches failed. Using the results that came back.",
                }
            ),
        })
