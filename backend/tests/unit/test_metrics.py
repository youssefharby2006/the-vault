import pytest
from prometheus_client import generate_latest

from config import MetricsSettings
from observability.metrics import (
    ANSWER_BUCKETS, OUTCOMES, PATHS, STAGE_SOURCES, STAGES, STATUSES, Metrics,
)


@pytest.mark.parametrize("name,value", [
    ("METRICS_HOST", "0.0.0.0"), ("METRICS_HOST", "example.com"),
    ("METRICS_PORT", "0"), ("METRICS_PORT", "65536"),
    ("METRICS_PORT", "not-a-port"), ("METRICS_ENABLED", "maybe"),
])
def test_settings_reject_unsafe_configuration(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        MetricsSettings.from_env()


def test_registry_holds_exactly_the_three_families_and_starts_at_zero():
    metrics = Metrics()
    families = {family.name for family in metrics.registry.collect()}
    # process_* comes from ProcessCollector and only exists on Linux, so it is
    # checked for absence of surprises rather than for presence.
    assert {f for f in families if f.startswith("vault_")} == {
        "vault_answers", "vault_answer_duration_seconds", "vault_stage_duration_seconds",
    }
    assert not families - {
        "vault_answers", "vault_answer_duration_seconds", "vault_stage_duration_seconds",
        "process_virtual_memory_bytes", "process_resident_memory_bytes",
        "process_start_time_seconds", "process_cpu_seconds", "process_open_fds",
        "process_max_fds",
    }
    for outcome in OUTCOMES:
        assert metrics.registry.get_sample_value("vault_answers_total", {"outcome": outcome}) == 0
        for path in PATHS:
            assert metrics.registry.get_sample_value(
                "vault_answer_duration_seconds_count", {"outcome": outcome, "path": path}
            ) == 0
    for stage in STAGES:
        for status in ("ok", "error"):
            assert metrics.registry.get_sample_value(
                "vault_stage_duration_seconds_count", {"stage": stage, "status": status}
            ) == 0


def test_no_label_can_carry_user_content():
    """Every label name and value is drawn from a closed set decided in code."""
    metrics = Metrics()
    metrics.observe_stage("retrieval", {"total_ms": 120, "status": "ok"})
    allowed_names = {"outcome", "path", "stage", "status", "le", "quantile"}
    for family in metrics.registry.collect():
        for sample in family.samples:
            assert set(sample.labels) <= allowed_names, sample.name
            assert sample.labels.get("outcome", "success") in OUTCOMES
            assert sample.labels.get("path", PATHS[0]) in PATHS
            assert sample.labels.get("stage", STAGES[0]) in STAGES
            assert sample.labels.get("status", "ok") in STATUSES
    assert b"trace" not in generate_latest(metrics.registry)


def test_answer_buckets_have_an_edge_at_each_prd_target():
    """p95 under 15 s internal and under 40 s with a web search (PRD section 13).

    With an edge at a target, how many answers met it is an exact bucket count
    rather than an interpolation between the neighbouring edges.
    """
    assert 15 in ANSWER_BUCKETS and 40 in ANSWER_BUCKETS
    assert list(ANSWER_BUCKETS) == sorted(ANSWER_BUCKETS)


@pytest.mark.parametrize("event,record,expected", [
    ("retrieval", {"total_ms": 1500, "status": "ok"}, ("retrieval", "ok", 1)),
    ("embedding", {"total_ms": 10, "status": "timeout"}, ("embedding", "timeout", 1)),
    # A status nobody declared becomes "error" instead of a new series.
    ("embedding", {"total_ms": 10, "status": "weird"}, ("embedding", "error", 1)),
    # Events outside the mapping, and records with no duration, are ignored.
    ("proposal", {"total_ms": 10, "status": "ok"}, ("retrieval", "ok", 0)),
    ("retrieval", {"status": "ok"}, ("retrieval", "ok", 0)),
    ("retrieval", {"total_ms": None, "status": "ok"}, ("retrieval", "ok", 0)),
    # A bool is an int in Python; it is not a duration.
    ("retrieval", {"total_ms": True, "status": "ok"}, ("retrieval", "ok", 0)),
])
def test_observe_stage_is_bounded_and_forgiving(event, record, expected):
    metrics = Metrics()
    metrics.observe_stage(event, record)
    stage, status, count = expected
    assert metrics.registry.get_sample_value(
        "vault_stage_duration_seconds_count", {"stage": stage, "status": status}
    ) == count


def test_observe_stage_records_seconds_not_milliseconds():
    metrics = Metrics()
    metrics.observe_stage("retrieval", {"total_ms": 2500, "status": "ok"})
    assert metrics.registry.get_sample_value(
        "vault_stage_duration_seconds_sum", {"stage": "retrieval", "status": "ok"}
    ) == 2.5


def test_one_claude_call_splits_into_waiting_and_working():
    """The wait and the execution are separate stages, and never added twice."""
    metrics = Metrics()
    metrics.observe_stage("claude_call", {
        "queue_wait_ms": 1200, "execution_ms": 15000,
        "total_ms": 16200, "status": "ok",
    })
    sums = {
        stage: metrics.registry.get_sample_value(
            "vault_stage_duration_seconds_sum", {"stage": stage, "status": "ok"})
        for stage in ("claude_queue", "claude_call")
    }
    assert sums == {"claude_queue": 1.2, "claude_call": 15.0}
    # total_ms is queue + execution, so reading it as well would double-count.
    assert sum(sums.values()) == 16.2


def test_every_stage_reads_a_field_and_every_source_event_is_reachable():
    """The mapping is the only place a stage label can come from."""
    labels = [stage for sources in STAGE_SOURCES.values() for stage, _ in sources]
    assert sorted(labels) == sorted(STAGES)
    assert len(set(labels)) == len(labels), "a stage label is declared twice"
    for event, sources in STAGE_SOURCES.items():
        assert event and sources, event
        for stage, field in sources:
            assert field.endswith("_ms"), f"{stage} reads {field}, which is not milliseconds"
