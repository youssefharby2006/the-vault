import asyncio
import json
import unittest

from claude.model import ClaudeEvaluation, ClaudePlan, ReviewedExternalEvidence
from LLM.model import Evidence
from orchestration.graph import build_graph
from orchestration.nodes.final_stream import (
    FinalStreamNode,
    INSUFFICIENT_EVIDENCE_ANSWER,
)
from orchestration.state import VaultState
from retrieve.model import RetrievedChunk
from tools.model import ExternalEvidence, ExternalSearchResponse


class FakeGenerationService:
    def __init__(self, pieces: list[str] | None = None):
        self.pieces = pieces or ["first ", "second"]
        self.calls = 0
        self.response_profiles: list[str] = []

    def stream_answer(
        self,
        question,
        evidence,
        history=None,
        response_profile="default",
    ):
        self.calls += 1
        self.response_profiles.append(response_profile)
        yield from self.pieces


class FakeClaudeService:
    def __init__(self, queries: list[str]):
        self.queries = queries
        self.review_calls = 0

    async def plan(
        self,
        question: str,
        history=None,
        document=None,
    ) -> ClaudePlan:
        return ClaudePlan(
            contextualized_question=question,
            queries=self.queries,
        )

    async def evaluate(
        self,
        contextualized_question: str,
        query: str,
        chunks: list[RetrievedChunk],
    ) -> ClaudeEvaluation:
        # The query name selects the branch. "partial" means the retrieved
        # chunk is usable AND something is still missing, which is what routes
        # the graph through external search; anything else is fully covered.
        if query == "partial":
            return ClaudeEvaluation(
                query=query,
                usable_chunk_indices=[0],
                missing_information=["external fact"],
            )

        # A second gap, so one search can fail while another succeeds.
        if query == "partial-b":
            return ClaudeEvaluation(
                query=query,
                usable_chunk_indices=[0],
                missing_information=["second external fact"],
            )

        # Nothing internal is usable: the answer depends entirely on the web.
        if query == "missing":
            return ClaudeEvaluation(
                query=query,
                usable_chunk_indices=[],
                missing_information=["external fact"],
            )

        return ClaudeEvaluation(
            query=query,
            usable_chunk_indices=[0],
            missing_information=[],
        )

    async def review_external_evidence(
        self,
        question: str,
        missing_information: list[str],
        external_results: list[ExternalSearchResponse],
    ) -> list[ReviewedExternalEvidence]:
        self.review_calls += 1
        return [
            ReviewedExternalEvidence(
                title="External title",
                url="https://example.com/external",
                relevant_evidence="Reviewed external evidence.",
            )
        ]


class FakeVaultSearch:
    async def run(self, request):
        return [
            RetrievedChunk(
                id=f"chunk-{request.query}",
                text=f"Internal evidence for {request.query}.",
                source=f"https://example.com/{request.query}",
                score=1.0,
            )
        ]


class FakeExternalSearch:
    def __init__(self):
        self.calls = 0

    def search(self, query: str) -> ExternalSearchResponse:
        self.calls += 1
        return ExternalSearchResponse(
            query=query,
            results=[
                ExternalEvidence(
                    id="W1",
                    text="Raw external evidence.",
                    source_type="external",
                    title="External title",
                    url="https://example.com/external",
                )
            ],
        )


class FailingExternalSearch:
    """The search provider is down, rate-limited, or the network is off."""

    def __init__(self):
        self.calls = 0

    def search(self, query: str) -> ExternalSearchResponse:
        self.calls += 1
        raise ConnectionError("the search provider could not be reached")


class FlakyExternalSearch(FakeExternalSearch):
    """Fails for some queries and answers the rest."""

    def __init__(self, fail_on: set[str]):
        super().__init__()
        self.fail_on = fail_on

    def search(self, query: str) -> ExternalSearchResponse:
        if query in self.fail_on:
            self.calls += 1
            raise TimeoutError("the search provider timed out")
        return super().search(query)


async def collect_graph(graph, state: VaultState):
    custom_events = []
    final_answer = None

    async for event in graph.astream(
        state,
        stream_mode=["updates", "custom"],
        version="v2",
    ):
        if event["type"] == "custom":
            custom_events.append(event["data"])
        elif event["type"] == "updates":
            for update in event["data"].values():
                if isinstance(update, dict) and "final_answer" in update:
                    final_answer = update["final_answer"]

    return custom_events, final_answer


class GraphStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_internal_only_route_reaches_final_stream(self):
        generation = FakeGenerationService()
        external_search = FakeExternalSearch()
        graph = build_graph(
            claude_service=FakeClaudeService(["covered"]),
            vault_search=FakeVaultSearch(),
            external_search=external_search,
            generation_service=generation,
        )

        events, final_answer = await collect_graph(
            graph,
            {"question": "question", "evidence": []},
        )

        self.assertEqual([event["event"] for event in events], [
            "stage",
            "sources",
            "token",
            "token",
        ])
        self.assertEqual(events[1]["data"]["sources"][0]["id"], 1)
        self.assertEqual(events[1]["data"]["sources"][0]["source"], "internal")
        self.assertEqual(final_answer, "first second")
        self.assertEqual(generation.calls, 1)
        self.assertEqual(generation.response_profiles, ["default"])
        self.assertEqual(external_search.calls, 0)

    async def test_slack_response_profile_reaches_only_final_generation(self):
        generation = FakeGenerationService(["answer"])
        node = FinalStreamNode(generation)

        from langgraph.graph import END, START, StateGraph

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", node.run)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)

        await collect_graph(
            builder.compile(),
            {
                "question": "question",
                "response_profile": "slack",
                "evidence": [
                    Evidence(
                        source="internal",
                        title="Internal title",
                        url="https://example.com/internal",
                        text="Reviewed evidence.",
                    )
                ],
            },
        )

        self.assertEqual(generation.response_profiles, ["slack"])

    async def test_internal_and_external_evidence_keep_one_ordered_source_list(self):
        generation = FakeGenerationService(["answer"])
        external_search = FakeExternalSearch()
        graph = build_graph(
            claude_service=FakeClaudeService(["partial"]),
            vault_search=FakeVaultSearch(),
            external_search=external_search,
            generation_service=generation,
        )

        events, final_answer = await collect_graph(
            graph,
            {"question": "question", "evidence": []},
        )

        sources_events = [event for event in events if event["event"] == "sources"]
        self.assertEqual(len(sources_events), 1)
        sources = sources_events[0]["data"]["sources"]
        self.assertEqual([source["id"] for source in sources], [1, 2])
        self.assertEqual(
            [source["source"] for source in sources],
            ["internal", "external"],
        )
        self.assertEqual(final_answer, "answer")
        self.assertEqual(external_search.calls, 1)

    async def test_the_graph_ends_at_the_answer(self):
        """Indexing the pages is not part of answering.

        It used to be the last node here, which meant the stream did not drain
        until a fetch, an embed and a database write had finished, long after
        the answer was on screen. The reader waited for work nobody was waiting
        for. It now runs after the request, so this graph must not contain it.
        """
        graph = build_graph(
            claude_service=FakeClaudeService(["partial"]),
            vault_search=FakeVaultSearch(),
            external_search=FakeExternalSearch(),
            generation_service=FakeGenerationService(["answer"]),
        )

        self.assertNotIn("ingestion", graph.nodes)

    async def test_empty_evidence_is_deterministic_and_skips_generation(self):
        generation = FakeGenerationService()
        node = FinalStreamNode(generation)

        from langgraph.graph import END, START, StateGraph

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", node.run)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)

        events, final_answer = await collect_graph(
            builder.compile(),
            {"question": "question", "evidence": []},
        )

        self.assertEqual([event["event"] for event in events], [
            "stage",
            "sources",
            "token",
        ])
        self.assertEqual(events[1]["data"]["sources"], [])
        self.assertEqual(events[2]["data"]["text"], INSUFFICIENT_EVIDENCE_ANSWER)
        self.assertEqual(final_answer, INSUFFICIENT_EVIDENCE_ANSWER)
        self.assertEqual(generation.calls, 0)

    async def test_api_adapter_emits_sse_and_done_after_graph_completion(self):
        import api

        generation = FakeGenerationService(["one", " two"])
        node = FinalStreamNode(generation)

        from langgraph.graph import END, START, StateGraph

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", node.run)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)

        previous_graph = api.compiled_graph
        api.compiled_graph = builder.compile()

        class ConnectedRequest:
            async def is_disconnected(self):
                return False

        try:
            chunks = [
                chunk
                async for chunk in api._stream_graph(
                    {
                        "question": "question",
                        "evidence": [
                            Evidence(
                                source="internal",
                                title="Internal title",
                                url="https://example.com/internal",
                                text="Reviewed evidence.",
                            )
                        ],
                    },
                    ConnectedRequest(),
                )
            ]
        finally:
            api.compiled_graph = previous_graph

        event_names = [
            chunk.splitlines()[0].removeprefix("event: ")
            for chunk in chunks
        ]
        self.assertEqual(event_names, [
            "stage",
            "sources",
            "token",
            "token",
            "done",
        ])

        done_data = json.loads(chunks[-1].splitlines()[1].removeprefix("data: "))
        self.assertEqual(done_data["answer"], "one two")

    async def test_api_adapter_returns_one_safe_error(self):
        import api

        from langgraph.graph import END, START, StateGraph

        def fail(_state):
            raise RuntimeError("sensitive internal details")

        builder = StateGraph(VaultState)
        builder.add_node("fail", fail)
        builder.add_edge(START, "fail")
        builder.add_edge("fail", END)

        previous_graph = api.compiled_graph
        api.compiled_graph = builder.compile()

        class ConnectedRequest:
            async def is_disconnected(self):
                return False

        try:
            chunks = [
                chunk
                async for chunk in api._stream_graph(
                    {"question": "question", "evidence": []},
                    ConnectedRequest(),
                )
            ]
        finally:
            api.compiled_graph = previous_graph

        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].startswith("event: error\n"))
        self.assertIn('"code": "graph_failed"', chunks[0])
        self.assertNotIn("sensitive internal details", chunks[0])

    async def test_api_adapter_reraises_client_cancellation(self):
        import api

        generation = FakeGenerationService(["answer"])
        node = FinalStreamNode(generation)

        from langgraph.graph import END, START, StateGraph

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", node.run)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)

        previous_graph = api.compiled_graph
        api.compiled_graph = builder.compile()

        class DisconnectedRequest:
            async def is_disconnected(self):
                return True

        try:
            with self.assertRaises(asyncio.CancelledError):
                async for _chunk in api._stream_graph(
                    {
                        "question": "question",
                        "evidence": [
                            Evidence(
                                source="internal",
                                title="Internal title",
                                url="https://example.com/internal",
                                text="Reviewed evidence.",
                            )
                        ],
                    },
                    DisconnectedRequest(),
                ):
                    pass
        finally:
            api.compiled_graph = previous_graph


if __name__ == "__main__":
    unittest.main()


class IndexingAfterTheAnswer(unittest.IsolatedAsyncioTestCase):
    """The pages behind an external answer, indexed once nobody is waiting.

    This is the half of the change the graph test cannot see. Ending the graph
    at the answer is only correct if the indexing still happens, and happens
    somewhere the reader's connection cannot cancel it.
    """

    def setUp(self):
        import api

        self.api = api
        self.original = api.ingest_external_evidence
        self.seen: list[int] = []
        self.addCleanup(self._restore)

    def _restore(self):
        self.api.ingest_external_evidence = self.original

    def _record(self, count: int = 0, fail: bool = False):
        def run(reviews):
            self.seen.append(len(reviews))
            if fail:
                raise RuntimeError("the database was unreachable")
            return count

        self.api.ingest_external_evidence = run

    async def _drain(self):
        # A snapshot: the done callbacks mutate the set as tasks finish.
        await asyncio.gather(*list(self.api._background), return_exceptions=True)

    async def test_the_answer_does_not_wait_for_it(self):
        self._record(count=7)

        self.api._index_external_pages([object(), object()], "trace")

        # Scheduled, not run. This is the whole point: the caller returns to
        # writing the SSE `done` event without awaiting any of it.
        self.assertEqual([], self.seen)

        await self._drain()

        self.assertEqual([2], self.seen)

    async def test_an_answer_with_no_external_pages_schedules_nothing(self):
        self._record()

        self.api._index_external_pages([], "trace")

        self.assertEqual(set(), self.api._background)

    async def test_the_task_is_held_while_it_runs(self):
        """asyncio keeps only a weak reference to a running task. Without a
        strong one, indexing can be collected halfway through."""
        self._record()

        self.api._index_external_pages([object()], "trace")

        self.assertEqual(1, len(self.api._background))

        await self._drain()

        # And released again, so the set does not grow with every question.
        self.assertEqual(set(), self.api._background)

    async def test_a_failure_costs_the_index_write_and_nothing_else(self):
        """The answer was delivered before this started. The same page is
        offered again by the next question that needs it."""
        self._record(fail=True)

        self.api._index_external_pages([object()], "trace")
        await self._drain()

        self.assertEqual([1], self.seen)

    async def test_the_stream_schedules_it_and_says_done(self):
        """The wiring, end to end: the answer completes, indexing is handed
        off, and `done` goes out. In that order, because `done` closes the
        connection and anything still owned by the request dies with it."""
        from langgraph.graph import END, START, StateGraph

        def answer(state):
            return {
                "final_answer": "an answer",
                "external_reviews": [
                    ReviewedExternalEvidence(
                        title="A page",
                        url="https://example.com/a",
                        relevant_evidence="Something the page says.",
                    ),
                    ReviewedExternalEvidence(
                        title="Another page",
                        url="https://example.com/b",
                        relevant_evidence="Something else.",
                    ),
                ],
            }

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", answer)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)

        scheduled: list[int] = []
        previous_graph = self.api.compiled_graph
        previous_index = self.api._index_external_pages
        self.api.compiled_graph = builder.compile()
        self.api._index_external_pages = lambda reviews, trace: scheduled.append(
            len(reviews)
        )

        class ConnectedRequest:
            async def is_disconnected(self):
                return False

        try:
            chunks = [
                chunk
                async for chunk in self.api._stream_graph(
                    {"question": "question", "evidence": []}, ConnectedRequest()
                )
            ]
        finally:
            self.api.compiled_graph = previous_graph
            self.api._index_external_pages = previous_index

        self.assertEqual([2], scheduled)
        self.assertIn("event: done", chunks[-1])


class WhenTheWebSearchFails(unittest.IsolatedAsyncioTestCase):
    """A failed public search costs that search, not the question.

    Before, one failed request to the search provider failed the whole question
    with "Unable to answer right now", even when the Vault held a usable
    answer. FR-15 wants the honest outcome instead: answer from what there is,
    or say plainly that there is not enough.
    """

    def graph(self, queries, external_search, generation=None):
        self.claude = FakeClaudeService(queries)
        self.generation = generation or FakeGenerationService(["answer"])
        return build_graph(
            claude_service=self.claude,
            vault_search=FakeVaultSearch(),
            external_search=external_search,
            generation_service=self.generation,
        )

    @staticmethod
    def stages(events):
        return [
            event["data"]["stage"] for event in events if event["event"] == "stage"
        ]

    async def test_it_still_answers_from_internal_evidence(self):
        search = FailingExternalSearch()
        graph = self.graph(["partial"], search)

        events, final_answer = await collect_graph(
            graph, {"question": "question", "evidence": []}
        )

        self.assertEqual(1, search.calls)
        self.assertEqual("answer", final_answer)
        self.assertEqual(1, self.generation.calls)

        sources = next(e for e in events if e["event"] == "sources")["data"]["sources"]
        self.assertEqual(["internal"], [source["source"] for source in sources])

    async def test_it_tells_the_reader_the_web_was_not_consulted(self):
        """Otherwise an internal-only answer reads as if the web was checked
        and had nothing to add."""
        graph = self.graph(["partial"], FailingExternalSearch())

        events, _ = await collect_graph(
            graph, {"question": "question", "evidence": []}
        )

        self.assertIn("external_unavailable", self.stages(events))

    async def test_nothing_is_reviewed_when_nothing_came_back(self):
        """A review call over an empty list costs a call and invites the
        model to fill the gap from memory."""
        graph = self.graph(["partial"], FailingExternalSearch())

        await collect_graph(graph, {"question": "question", "evidence": []})

        self.assertEqual(0, self.claude.review_calls)

    async def test_with_no_evidence_at_all_it_says_so_plainly(self):
        graph = self.graph(["missing"], FailingExternalSearch())

        _, final_answer = await collect_graph(
            graph, {"question": "question", "evidence": []}
        )

        self.assertEqual(INSUFFICIENT_EVIDENCE_ANSWER, final_answer)
        self.assertEqual(0, self.generation.calls)

    async def test_one_failed_search_of_two_keeps_the_other(self):
        search = FlakyExternalSearch(fail_on={"second external fact"})
        graph = self.graph(["partial", "partial-b"], search)

        events, _ = await collect_graph(
            graph, {"question": "question", "evidence": []}
        )

        self.assertEqual(2, search.calls)
        self.assertEqual(1, self.claude.review_calls)
        self.assertIn("external_partial", self.stages(events))

        sources = next(e for e in events if e["event"] == "sources")["data"]["sources"]
        self.assertIn("external", [source["source"] for source in sources])

    async def test_the_stream_ends_in_done_not_error(self):
        """The bug as the reader saw it."""
        import api

        previous_graph = api.compiled_graph
        api.compiled_graph = self.graph(["partial"], FailingExternalSearch())

        class ConnectedRequest:
            async def is_disconnected(self):
                return False

        try:
            chunks = [
                chunk
                async for chunk in api._stream_graph(
                    {"question": "question", "evidence": []}, ConnectedRequest()
                )
            ]
        finally:
            api.compiled_graph = previous_graph

        self.assertFalse(any("event: error" in chunk for chunk in chunks))
        self.assertIn("event: done", chunks[-1])
