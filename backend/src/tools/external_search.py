import os
import time

from dotenv import load_dotenv
from tavily import TavilyClient

from timing import elapsed_ms, log_timing
from tools.model import ExternalEvidence, ExternalSearchResponse


class ExternalSearch:
    def __init__(
        self,
        client: TavilyClient | None = None,
        *,
        api_key: str | None = None,
        max_results: int = 4,
    ):
        if max_results < 1:
            raise ValueError("max_results must be at least 1")

        load_dotenv()
        self._client = client
        self._api_key = api_key or os.getenv("TAVILY_API_KEY")
        self._max_results = max_results

    def search(self, query: str) -> ExternalSearchResponse:
        # The only outbound call in the system, so it is the only stage whose
        # duration depends on something other than this machine. Worth telling
        # apart from local slowness. The query is counted rather than written:
        # even sanitized, it is derived from a client document.
        started = time.perf_counter()

        try:
            response = self._get_client().search(
                query=query,
                max_results=self._max_results,
            )
        except Exception as exc:
            log_timing(
                "external_search",
                query_chars=len(query),
                total_ms=elapsed_ms(started),
                status="error",
                error=type(exc).__name__,
            )
            raise

        evidence = [
            ExternalEvidence(
                id=f"W{index}",
                text=result.get("content", ""),
                source_type="external",
                title=result.get("title"),
                url=result.get("url"),
            )
            for index, result in enumerate(response.get("results", []), start=1)
        ]

        log_timing(
            "external_search",
            query_chars=len(query),
            results=len(evidence),
            total_ms=elapsed_ms(started),
            status="ok",
        )

        return ExternalSearchResponse(query=query, results=evidence)

    def _get_client(self) -> TavilyClient:
        if self._client is None:
            if not self._api_key:
                raise RuntimeError(
                    "TAVILY_API_KEY is required when external search is needed."
                )
            self._client = TavilyClient(api_key=self._api_key)

        return self._client
