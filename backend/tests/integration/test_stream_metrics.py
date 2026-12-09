import asyncio
from contextlib import aclosing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from observability import instrumentation as inst
from observability.metrics import Metrics


@pytest.fixture
def metrics(monkeypatch):
    result = Metrics()
    monkeypatch.setattr(inst, "metrics", result)
    return result


def durations(metrics, suffix="_count", **labels):
    """One answer-duration sample summed over every series matching `labels`."""
    return sum(
        sample.value
        for family in metrics.registry.collect()
        if family.name == "vault_answer_duration_seconds"
        for sample in family.samples
        if sample.name == "vault_answer_duration_seconds" + suffix
        and all(sample.labels.get(key) == value for key, value in labels.items())
    )


def assert_outcome(metrics, outcome):
    for label in ("success", "error", "cancelled"):
        assert metrics.registry.get_sample_value("vault_answers_total", {"outcome": label}) == int(label == outcome)
    # One duration, under the same outcome, and on no route: nothing here
    # reported one.
    assert durations(metrics) == 1
    assert durations(metrics, outcome=outcome, path="unknown") == 1


@pytest.mark.parametrize("ending,outcome", [
    ("done", "success"), ("error", "error"), ("raise", "error"),
    ("disconnect", "cancelled"), ("exhausted", "cancelled"),
])
def test_terminal_outcomes_and_private_payloads(metrics, ending, outcome):
    @inst.observe_answers
    async def events():
        yield "token", {"text": "private answer"}
        if ending == "raise":
            raise RuntimeError("private failure")
        if ending == "disconnect":
            raise asyncio.CancelledError
        if ending != "exhausted":
            yield ending, {}
    async def scenario():
        try:
            async with aclosing(events()) as stream:
                async for _ in stream:
                    pass
        except (RuntimeError, asyncio.CancelledError):
            pass
    asyncio.run(scenario())
    assert_outcome(metrics, outcome)
    assert b"private" not in generate_latest(metrics.registry)


def test_stream_error_after_http_200_is_not_success(metrics):
    app = FastAPI()
    @inst.observe_answers
    async def events():
        yield "token", {"text": "hello"}
        yield "error", {}
        yield "done", {}  # An error cannot be overwritten by a later done.
    @app.get("/ask")
    async def ask():
        async def body():
            async with aclosing(events()) as stream:
                async for name, payload in stream:
                    yield f"event: {name}\ndata: {{}}\n\n"
        return inst.AnswerStreamingResponse(body(), media_type="text/event-stream")
    with TestClient(app) as client:
        response = client.get("/ask")
        assert response.status_code == 200 and "event: error" in response.text
    assert_outcome(metrics, "error")


@pytest.mark.parametrize("event", ["token", "done", "error"])
def test_send_disconnect_closes_suspended_generator(metrics, event):
    closed = []
    @inst.observe_answers
    async def events():
        try:
            yield event, {}
            await asyncio.Event().wait()
        finally:
            closed.append(True)
    async def scenario():
        async def body():
            async with aclosing(events()) as stream:
                async for _ in stream:
                    yield "data: {}\n\n"
        async def send(message):
            if message["type"] == "http.response.body":
                raise OSError("client disconnected")
        with pytest.raises(OSError):
            await inst.AnswerStreamingResponse(body()).stream_response(send)
    asyncio.run(scenario())
    assert closed == [True]
    assert_outcome(metrics, "error" if event == "error" else "cancelled")


def test_nonstreaming_return_after_done_records_one_duration(metrics, monkeypatch):
    clock = iter([10.0, 12.5])
    monkeypatch.setattr(inst.time, "perf_counter", lambda: next(clock))
    @inst.observe_answers
    async def events():
        yield "done", {}
    async def scenario():
        async with aclosing(events()) as stream:
            async for name, payload in stream:
                if name == "done":
                    return
    asyncio.run(scenario())
    assert_outcome(metrics, "success")
    assert durations(metrics, "_sum") == 2.5


def test_concurrent_answers_keep_separate_outcomes(metrics):
    @inst.observe_answers
    async def events(ending):
        yield "token", {}
        await asyncio.sleep(0)
        yield ending, {}
    async def consume(ending):
        async with aclosing(events(ending)) as stream:
            async for _ in stream:
                pass
    async def scenario():
        await asyncio.gather(consume("done"), consume("error"))
    asyncio.run(scenario())
    for outcome in ("success", "error"):
        assert metrics.registry.get_sample_value("vault_answers_total", {"outcome": outcome}) == 1
    assert durations(metrics) == 2


def test_route_reported_inside_an_answer_labels_its_duration(metrics):
    @inst.observe_answers
    async def events(path):
        inst.record_answer_path(path)
        yield "done", {}
    async def consume(path):
        async with aclosing(events(path)) as stream:
            async for _ in stream:
                pass
    async def scenario():
        # Concurrent, so each answer's route must stay with that answer.
        await asyncio.gather(consume("internal"), consume("deep_search"))
    asyncio.run(scenario())
    assert durations(metrics, outcome="success", path="internal") == 1
    assert durations(metrics, outcome="success", path="deep_search") == 1
    assert durations(metrics, path="unknown") == 0


def test_undeclared_route_is_unknown_and_none_is_recorded_outside_an_answer(metrics):
    # No answer in progress: there is nothing to label, and nothing fails.
    inst.record_answer_path("internal")
    @inst.observe_answers
    async def events():
        inst.record_answer_path("a question someone typed")
        yield "done", {}
    async def scenario():
        async with aclosing(events()) as stream:
            async for _ in stream:
                pass
    asyncio.run(scenario())
    assert durations(metrics) == 1
    assert durations(metrics, outcome="success", path="unknown") == 1
    assert b"someone typed" not in generate_latest(metrics.registry)
