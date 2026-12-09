# Lightweight Vault monitoring

Prometheus scrapes two targets: the API's private metrics listener and Node
Exporter. Grafana displays **one dashboard with twelve panels**: scrape health;
answer outcomes, rate and failure percentage; average and p95 answer duration
per route (internal, deep search, local commands), with the PRD's 15 s and 40 s
targets drawn on; per-stage p95 and failure percentage across the RAG pipeline;
the API process's own memory; and the VM's CPU, RAM and disk usage.

- **Deploy and run it on the VM:** [setup and operation](SETUP.md), including
  how the Compose file works, daily use and troubleshooting.
- **Understand and present it:** [intern learning guide](INTERN-GUIDE.md).
- **Application instrumentation:** [metrics](../../backend/src/observability/metrics.py),
  [answer wrapper](../../backend/src/observability/instrumentation.py),
  [listener lifecycle](../../backend/src/observability/runtime.py).
- **Infrastructure:** [Compose](../../compose.observability.yml),
  [scrape configuration](prometheus.yml), [dashboard JSON](grafana/dashboards/vault-lightweight.json).

| Component | Listen address | Role |
| --- | --- | --- |
| Vault API/UI | 127.0.0.1:8000 | Existing application |
| API metrics | 127.0.0.1:9101 | Answer counter, answer duration by outcome and route, stage durations, process stats |
| Node Exporter | 127.0.0.1:9100 | Guest-visible CPU, memory and filesystems |
| Prometheus | 127.0.0.1:9090 | Scrape every 30s; retain up to 7d / 5GB of blocks |
| Grafana | 127.0.0.1:3000 | Dashboard; operator access through Tailscale HTTPS 8443 |

This setup targets the existing **single-worker Linux VM**. The Compose host
networking addresses refer to that VM. Use an SSH tunnel for Prometheus.
The application and monitoring are separate deployments with persistent host data.

There are no custom alerts, recording rules, dependency probes, monitoring
freshness database, or dashboard/configuration generators. Stage metrics cover
the six stages named in `observability/metrics.py`; everything else the backend
times stays in the `VaultTiming` logs, which continue to operate unchanged and
remain the place to look for one specific run. Grafana's own internal database
remains necessary for its account and dashboard state.

`up` confirms a successful scrape, not that users can get answers. Answer counts
cover operations entering `_ask_events`, not login/validation failures or every
API feature. Monitoring on the same VM cannot independently report a VM outage.
If the metrics port cannot be bound, the API logs it at ERROR and keeps
answering without metrics; the `vault` target then shows down.

## Proxmox LXC validation

Before calling these VM utilization metrics, compare `node_memory_MemTotal_bytes`
with `free -b`, filesystem values with `df -B1`, and CPU series with `/proc/stat`
and the guest's CPU allocation. An LXC guest shares a kernel; LXCFS visibility
and cgroup quotas can differ. Check `/sys/fs/cgroup/cpu.max` and `memory.max`.
CPU utilization is averaged over visible cores, not normalized to a cgroup quota.
If a collector exposes the physical host rather than this guest, disable that
collector and document the missing panel. Do not weaken guest isolation to fill it.

## Repository checks

```bash
uv run --project backend --with pytest==9.1.1 pytest -q \
  backend/tests/unit/test_metrics.py \
  backend/tests/integration/test_metrics_endpoint.py \
  backend/tests/integration/test_stream_metrics.py \
  backend/tests/integration/test_stage_metrics.py \
  backend/tests/integration/test_answer_path_metrics.py

uv run --project backend python ops/validate_dashboard.py
```

CI runs both, validates Compose, shell and systemd syntax, and uses `promtool
check config` for Prometheus. `validate_dashboard.py` fails when a panel names a
metric nothing exports, which is otherwise a silently empty panel. It imports
the application's registry, so it needs the backend's dependencies.
The setup guide includes the checks to run on the real VM.
