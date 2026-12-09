"""Offline check that the dashboard asks for metrics the application exports.

A dashboard is JSON; a metric name in it is a string. Nothing in Grafana or
Prometheus objects to a query naming a series that no longer exists, so a
renamed metric shows up as a panel that is simply empty, which looks exactly
like an idle system. This runs in CI so the rename fails the build instead.

Node Exporter's names are checked against a fixed list rather than a live
scrape: it runs on the VM, not here, and its collectors are pinned in
ops/observability/node-exporter.service.
"""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "ops/observability/grafana/dashboards/vault-lightweight.json"
DATASOURCE = ROOT / "ops/observability/grafana/provisioning/datasources/prometheus.yml"
PROMETHEUS = ROOT / "ops/observability/prometheus.yml"

# What --collector.cpu, --collector.meminfo and --collector.filesystem export.
NODE_METRICS = {
    "node_cpu_seconds_total",
    "node_memory_MemAvailable_bytes",
    "node_memory_MemTotal_bytes",
    "node_filesystem_avail_bytes",
    "node_filesystem_size_bytes",
}
# Synthesised by Prometheus itself, one per scrape target.
BUILT_IN = {"up"}
# prometheus_client's ProcessCollector, which reads /proc and so exports
# nothing on a developer's Windows machine while exporting all of this on the
# Linux VM. Listed rather than collected for the same reason as NODE_METRICS.
PROCESS_METRICS = {
    "process_cpu_seconds_total",
    "process_resident_memory_bytes",
    "process_virtual_memory_bytes",
    "process_open_fds",
    "process_max_fds",
    "process_start_time_seconds",
}
# Suffixes prometheus_client appends to a histogram.
HISTOGRAM_SUFFIXES = ("_bucket", "_count", "_sum")
METRIC_NAME = re.compile(r"\b[a-zA-Z_:][a-zA-Z0-9_:]*\b(?=\s*[{\[]|\s*\))")
# PromQL function names and label names. A label inside `by (...)` or a
# matcher looks exactly like a metric name to the pattern above, so the two are
# told apart by this list rather than by parsing PromQL properly.
PROMQL_KEYWORDS = {
    "sum", "rate", "increase", "avg", "by", "le", "histogram_quantile", "irate",
    "max", "min", "job", "outcome", "path", "stage", "status", "instance", "mode",
    "fstype", "mountpoint",
}


def exported_metric_names():
    """Every series name the application's own registry produces.

    Imported rather than copied: a list of names kept here would drift from the
    code, which is the exact failure this script exists to catch. The cost is
    that it needs the backend's dependencies, so run it the way CI does:

        uv run --project backend python ops/validate_dashboard.py
    """
    sys.path.insert(0, str(ROOT / "backend/src"))
    try:
        from observability.metrics import Metrics
    except ImportError as exc:
        raise SystemExit(
            f"FAIL: {exc}. This check imports the application's metric registry.\n"
            "      Run it with the backend's dependencies:\n"
            "      uv run --project backend python ops/validate_dashboard.py"
        ) from None

    names = set()
    for family in Metrics().registry.collect():
        names.add(family.name)
        for sample in family.samples:
            names.add(sample.name)
        if family.type == "histogram":
            names.update(family.name + suffix for suffix in HISTOGRAM_SUFFIXES)
    return names


def queries(dashboard):
    for panel in dashboard.get("panels", []):
        for target in panel.get("targets", []):
            expression = target.get("expr")
            if expression:
                yield panel.get("title", "?"), target.get("datasource", {}), expression


def main():
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    known = exported_metric_names() | NODE_METRICS | PROCESS_METRICS | BUILT_IN
    datasource_uid = re.search(r"^\s*uid:\s*(\S+)", DATASOURCE.read_text(encoding="utf-8"), re.M).group(1)
    scrape_jobs = set(re.findall(r"^\s*-\s*job_name:\s*(\S+)", PROMETHEUS.read_text(encoding="utf-8"), re.M))

    problems, checked = [], 0
    for title, datasource, expression in queries(dashboard):
        checked += 1
        if datasource.get("uid") not in (None, datasource_uid):
            problems.append(f"{title!r} queries datasource {datasource.get('uid')!r}, not {datasource_uid!r}")
        for name in METRIC_NAME.findall(expression):
            if name in PROMQL_KEYWORDS:
                continue
            if name not in known:
                problems.append(f"{title!r} queries {name!r}, which nothing exports")
        for job in re.findall(r'job\s*=~?\s*"([^"]+)"', expression):
            for one in job.split("|"):
                if one not in scrape_jobs:
                    problems.append(f"{title!r} filters on job {one!r}, which prometheus.yml does not scrape")
    if not checked:
        problems.append("The dashboard contains no queries to check")
    if problems:
        print("FAIL: " + "\n      ".join(problems))
        return 1
    print(f"PASS: {checked} dashboard queries name exported metrics and configured scrape jobs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
