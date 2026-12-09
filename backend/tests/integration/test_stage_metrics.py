"""The timing seam and the metrics runtime, together.

These are the two halves that make a pipeline stage show up on the dashboard:
timing.log_timing offers every record to its observers, and MetricsRuntime is
what subscribes. Testing them apart would miss the wiring, which is the part
that breaks.
"""
import asyncio
from dataclasses import replace

import pytest

import timing
from config import MetricsSettings
from observability import runtime
from observability.metrics import Metrics


@pytest.fixture
def isolated(monkeypatch):
    """A private registry and a clean observer list for one test."""
    metrics = Metrics()
    monkeypatch.setattr(runtime, "metrics", metrics)
    monkeypatch.setattr(timing, "_observers", [])
    return metrics


def count(metrics, stage, status):
    return metrics.registry.get_sample_value(
        "vault_stage_duration_seconds_count", {"stage": stage, "status": status}
    )


def test_a_timed_block_reaches_the_registry(isolated):
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), port=0))

    async def scenario():
        await monitor.start()
        try:
            with timing.timed("retrieval", query_chars=12):
                pass
            with pytest.raises(RuntimeError):
                with timing.timed("embedding"):
                    raise RuntimeError("upstream is down")
        finally:
            await monitor.close()

    asyncio.run(scenario())
    assert count(isolated, "retrieval", "ok") == 1
    assert count(isolated, "embedding", "error") == 1


def test_nothing_is_recorded_before_start_or_after_close(isolated):
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), port=0))
    timing.log_timing("retrieval", total_ms=10, status="ok")
    assert count(isolated, "retrieval", "ok") == 0

    async def scenario():
        await monitor.start()
        timing.log_timing("retrieval", total_ms=10, status="ok")
        await monitor.close()
        timing.log_timing("retrieval", total_ms=10, status="ok")

    asyncio.run(scenario())
    assert count(isolated, "retrieval", "ok") == 1
    assert timing._observers == []


def test_disabled_metrics_records_no_stages(isolated):
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), enabled=False))

    async def scenario():
        await monitor.start()
        timing.log_timing("retrieval", total_ms=10, status="ok")
        await monitor.close()

    asyncio.run(scenario())
    assert count(isolated, "retrieval", "ok") == 0


def test_a_failing_observer_cannot_break_the_operation_or_the_log(isolated, caplog):
    def broken(event, record):
        raise ValueError("sink is broken")

    timing.add_observer(broken)
    timing.add_observer(isolated.observe_stage)
    with caplog.at_level("INFO", logger="uvicorn.error"):
        timing.log_timing("retrieval", total_ms=250, status="ok")

    assert any(timing.EVENT_PREFIX in record.getMessage() for record in caplog.records)
    assert any(record.levelname == "ERROR" for record in caplog.records)
    # The observer registered after the broken one still ran.
    assert count(isolated, "retrieval", "ok") == 1


def test_registration_is_idempotent_so_a_restart_does_not_double_count(isolated):
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), port=0))

    async def scenario():
        await monitor.start()
        await monitor.start()
        timing.log_timing("retrieval", total_ms=10, status="ok")
        await monitor.close()

    asyncio.run(scenario())
    assert count(isolated, "retrieval", "ok") == 1
