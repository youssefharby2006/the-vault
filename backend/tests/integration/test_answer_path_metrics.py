"""The route an answer took reaches its duration's `path` label.

Driven through api._ask_events with a stand-in graph, because the route is
decided inside that generator and nowhere else can see it: the events it
yields look the same whether or not the web was searched.
"""
import asyncio
from contextlib import aclosing
from unittest.mock import patch

import pytest
from langgraph.graph import END, START, StateGraph

import api
from observability import instrumentation as inst
from observability.metrics import Metrics
from orchestration.state import VaultState


class ConnectedRequest:
    async def is_disconnected(self):
        return False


def graph(missing=None):
    """`final_stream`, preceded by `collect_missing` when `missing` is given."""
    builder = StateGraph(VaultState)
    builder.add_node("final_stream", lambda state: {"final_answer": "An answer"})
    if missing is None:
        builder.add_edge(START, "final_stream")
    else:
        builder.add_node("collect_missing", lambda state: {"missing_information": missing})
        builder.add_edge(START, "collect_missing")
        builder.add_edge("collect_missing", "final_stream")
    builder.add_edge("final_stream", END)
    return builder.compile()


@pytest.mark.parametrize("source,missing,path", [
    ("documents", [], "internal"),
    ("documents", ["a fact the corpus lacks"], "deep_search"),
    ("comments", None, "local"),
    # A corpus answer that ended without a routing decision is not guessed at.
    ("documents", None, "unknown"),
])
def test_answer_duration_carries_the_route(monkeypatch, source, missing, path):
    metrics = Metrics()
    monkeypatch.setattr(inst, "metrics", metrics)

    async def scenario():
        events = api._ask_events({"question": "Question", "source": source}, ConnectedRequest())
        async with aclosing(events) as stream:
            names = [name async for name, _ in stream]
        assert names[-1] == "done"

    with patch.object(api, "compiled_graph", graph(missing)):
        asyncio.run(scenario())

    assert metrics.registry.get_sample_value(
        "vault_answer_duration_seconds_count", {"outcome": "success", "path": path}
    ) == 1
    assert metrics.registry.get_sample_value(
        "vault_answers_total", {"outcome": "success"}
    ) == 1
