> Historical proposal: this document describes a broader design, not the shipped
> lightweight implementation. See [current monitoring](../../ops/observability/README.md)
> and the [intern guide](../../ops/observability/INTERN-GUIDE.md).

# The Vault: Prometheus and Grafana observability

**Technical executive summary | 16 September 2026 | Proposed implementation**

## Executive recommendation

Add a small, private monitoring stack alongside the Vault: **Prometheus** collects and stores numerical metrics, **Grafana** presents dashboards, exporters expose infrastructure metrics, and **Alertmanager** delivers operational alerts. Instrument the Vault itself to measure answer success, latency, generation queueing, and ingestion freshness. Infrastructure monitoring alone cannot tell whether the assistant is successfully answering questions.

Start on the existing VM with bounded storage and memory, then move Prometheus, Grafana, and alerting to a separate monitoring machine if capacity or availability requirements grow. An independent availability check is needed to detect loss of the entire VM: monitoring on that VM fails with it. Keep metrics local/private; no hosted telemetry service is required.

This document describes the implementation to build. It does not install software or change the deployed services. Deployment facts below come from the repository, not a live inspection of the VM.

## Current architecture and integration points

The production design differs from the development `docker-compose.yml`:

| Existing component | Repository-defined deployment | Observability implication |
|---|---|---|
| VM / guest | Debian 13, Proxmox LXC, 4 cores, 12 GB RAM, no GPU | Monitor guest capacity and cgroup limits; GPU monitoring is unnecessary. |
| Vault API and frontend | One Uvicorn worker under `vault-api.service`, listening on `127.0.0.1:8000`; API serves the React build | Instrument Python and streaming request outcomes; no separate frontend server exporter is needed. |
| PostgreSQL / pgvector | Docker, loopback port 5432, 1.5 GB memory ceiling | Use PostgreSQL exporter plus container resource metrics. |
| Ollama | Docker, loopback port 11434, 5 GB ceiling; supplies embeddings | Measure embedding latency in the Vault and Ollama container pressure. |
| Claude generation | Host CLI subprocesses inside the API service; API unit has `MemoryMax=2500M` | Measure queue and execution time; observe the whole service cgroup, including child processes. |
| Background work | ClickUp / Notion sync and refresh tasks; optional separate `vault-slack.service` | Track enabled state, execution outcomes, and last successful completion. Separate processes need their own metrics source. |
| Access and operations | Tailscale Serve, immutable releases under `/srv/vault`, timing logs and an existing health-monitor script | Preserve private access and release rollback; add metrics beside existing logs. |

Sources: [server Compose](../../compose.server.yml), [API service](../../ops/vault-api.service), [deployment plan](../vm-mvp-deployment-plan.md), [frontend serving](../frontend-serving.md), [API](../../backend/src/api.py), and [timing instrumentation](../../backend/src/timing.py).

The current code has health JSON and structured `VaultTiming` logs, but no Prometheus instrumentation. `/api/health` evaluates generation readiness and graph state; it can return **HTTP 200 with `status: degraded`**. It is not a complete live database or end-to-end answer test.

## Target implementation

```mermaid
flowchart LR
    N[Node Exporter: guest and systemd] -->|metrics| P[Prometheus]
    C[cAdvisor: Docker resources] -->|metrics| P
    D[PostgreSQL exporter] -->|metrics| P
    V[Vault Python metrics: port 9101] -->|metrics| P
    H[Blackbox exporter: health response] -->|probe results| P
    P -->|PromQL queries / results| G[Grafana dashboards]
    P -->|firing alerts| A[Alertmanager]
    A --> R[Configured operations receiver]
    U[Operator on tailnet] -->|HTTPS and Grafana login| G
    X[Independent tailnet monitor] -->|availability probe| VM[Vault VM]
```

Prometheus initiates periodic HTTP scrapes. Grafana queries Prometheus; it does not query the Vault database for dashboard data. Logs stay in journald and the existing log files. Central log search or distributed traces would be a separate extension, such as Loki or OpenTelemetry, outside this first phase.

### Networking decision

For this Linux deployment, run the monitoring containers with `network_mode: host` and explicitly bind **every monitoring listener to `127.0.0.1`**. Install Node Exporter directly in the guest under systemd. This makes the existing loopback-only API and database reachable without changing their bindings. Host networking shares the guest network namespace; Compose `ports:` mappings are not used. See [Docker host networking](https://docs.docker.com/engine/network/drivers/host/).

This corrects an assumption in the older deployment plan: `host.docker.internal:host-gateway` in a bridged container does not reach a service listening exclusively on host `127.0.0.1`. The addresses in the examples below depend on host networking.

Expose only Grafana through a separate Tailscale Serve HTTPS mapping, for example tailnet port 8443 to `http://127.0.0.1:3000`. Restrict that port to operators through tailnet policy, require Grafana authentication, and disable anonymous access and self-signup. Keep the existing Vault mapping on 443. [Tailscale Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve).

## What must be installed on the VM

Docker Engine, Compose, systemd, Python/uv, and Tailscale are existing prerequisites. The additions are:

| Component | Installation / listener | Required configuration |
|---|---|---|
| Prometheus | Pinned container image; `127.0.0.1:9090` | Scrape targets, rule files, Alertmanager address, persistent TSDB, retention, memory limit. |
| Grafana | Pinned container image; `127.0.0.1:3000` | Provisioned Prometheus data source and dashboards, persistent `/var/lib/grafana`, admin secret, external HTTPS root URL. Set `GF_SERVER_HTTP_ADDR=127.0.0.1`. |
| Node Exporter | Pinned Linux amd64 binary or reviewed Debian package; systemd service; `127.0.0.1:9100` | `--web.listen-address=127.0.0.1:9100`, selected systemd collector and textfile directory. Run with only the read access its collectors need. |
| `prometheus-client` | Add to the backend dependency manifests and regenerate `backend/uv.lock`; install through the normal release build | Shared metric registry, HTTP / application instrumentation, dedicated loopback metrics listener on 9101. |
| PostgreSQL exporter | Pinned container image; `127.0.0.1:9187` | `--web.listen-address=127.0.0.1:9187`; connect to `127.0.0.1:5432` using a dedicated monitoring login. |
| Blackbox exporter | Pinned container image; `127.0.0.1:9115` | `--web.listen-address=127.0.0.1:9115`; HTTP health module that checks response content as well as status. |
| Alertmanager | Pinned container image; `127.0.0.1:9093` | Loopback web listener, disable clustering for this single instance, persistent silence state, routing and receiver secret. |
| cAdvisor | Optional second-stage container; `127.0.0.1:8080` | Configure its listener explicitly; host filesystem/cgroup and Docker storage mounts matched to the guest. Validate LXC compatibility before enabling. |

Node Exporter supplies Linux system metrics; cAdvisor supplies container metrics. Neither automatically instruments RAG operations. Reference: [Node Exporter guide](https://prometheus.io/docs/guides/node-exporter/) and [cAdvisor guide](https://prometheus.io/docs/guides/cadvisor/).

For PostgreSQL, create a dedicated login with `CONNECT` on the Vault database and the `pg_monitor` role; avoid the application owner or a superuser. Store its password in a restricted secret file using the exporter's supported file-based settings. Enable only needed collectors and avoid exporting SQL text. Measure vector-search latency in the application; the exporter does not understand retrieval quality. [PostgreSQL exporter configuration](https://github.com/prometheus-community/postgres_exporter).

LXC is a containerized guest, not a separate kernel. Validate that CPU, memory, filesystem, and cgroup readings reflect the guest's allocation; some collectors may be unavailable or show host-wide values. cAdvisor can need extensive host access and may be constrained by nesting. Do not weaken the guest's isolation just to populate a dashboard. If needed, use narrowly scoped, timer-produced textfile metrics for approved containers and service cgroups. Physical Proxmox host monitoring requires an additional collector outside this guest.

## Application changes needed

Create `backend/src/observability.py` to define a single metrics registry and bounded metric families. Start a dedicated metrics server from the API lifecycle using `prometheus_client.start_http_server(9101, addr="127.0.0.1", registry=...)`, and close it on shutdown. This listener belongs to the same API process and exposes `/metrics` without exposing telemetry through the user-facing port 8000. The current single-worker model fits this approach; multiple workers would require a revised collection and listener strategy. [Python metrics HTTP server](https://prometheus.github.io/client_python/exporting/http/).

Instrument the existing timing seam in `backend/src/timing.py`, mapping approved events and fields explicitly into metrics and converting milliseconds to seconds. Preserve its diagnostic logging. Add ASGI request instrumentation in `api.py` and completion instrumentation inside streaming generators: an SSE response may start with HTTP 200 and later fail, so HTTP status alone cannot measure answer success. Record cancellation separately, finalize in-flight gauges in `finally`, and measure first-token latency and full-stream duration separately.

All `vault_*` names below are **proposed**, not existing endpoints or metrics:

| Metric family / type | Purpose and bounded labels |
|---|---|
| `vault_http_requests_total` / counter; `vault_http_request_duration_seconds` / histogram | HTTP rate, errors, and duration by method, normalized route template, status class. Exclude health/telemetry traffic from user traffic panels. |
| `vault_answers_total` / counter | Terminal outcomes by flow/source and outcome: success, error, cancelled. Include errors delivered inside SSE. |
| `vault_answer_duration_seconds`, `vault_first_token_seconds` / histograms | Full answer and first-token latency by bounded flow. Use buckets covering seconds through several minutes. |
| `vault_stage_duration_seconds` / histogram | Retrieval, embedding, sanitization, generation, and other allowlisted stages. |
| `vault_generation_queue_wait_seconds` / histogram; `vault_requests_in_flight` / gauge | Identify queue saturation versus slow model execution. |
| `vault_dependency_ready` / gauge | Cached readiness by dependency; expose the observation age separately. Refresh in a bounded background check, never by invoking models during a scrape. |
| `vault_sync_runs_total` / counter; `vault_sync_last_success_timestamp_seconds` / gauge; `vault_sync_enabled` / gauge | Connector / refresh results and freshness by source. Persist last success across restarts and distinguish partial runs from successful completion. |
| `vault_ingested_documents_total` / counter | Changed, skipped, and failed documents by source and outcome. |
| `vault_build_info` / info-style gauge | Release SHA for deployment correlation; keep release labels off high-volume metric families. |

Do not label metrics with questions, document names/text, URLs, users, emails, task IDs, conversation IDs, trace IDs, or exception messages. Use normalized routes such as `/api/conversations/{id}` and a finite error classification. Track corpus size through a periodic cached aggregate rather than scanning tables on every scrape. Metrics show operational health; answer correctness still needs retrieval/generation evaluation.

Python process metrics cover the API interpreter, not the complete Claude subprocess tree. Enable a narrowly filtered Node Exporter systemd collector for unit state, and collect cgroup memory/CPU and restart counters separately where supported. For optional Slack, collect `vault-slack.service` state and add separate application metrics only if message-processing visibility is needed. For backup and other short-lived jobs, atomically write last-success timestamps to Node Exporter's textfile directory.

## Configuration and repository layout

Keep observability in an independent Compose project, `vault-observability`, so application deployment or rollback does not restart its monitoring. Use a separately activated monitoring release and persistent state under `/srv/vault/shared/observability`; avoid bind mounts through the application's moving `current` symlink.

Proposed new implementation files:

```text
compose.observability.yml
ops/observability/
  prometheus.yml
  rules/vault.yml
  blackbox.yml
  alertmanager.yml
  grafana/provisioning/datasources/prometheus.yml
  grafana/provisioning/dashboards/vault.yml
  grafana/dashboards/{overview,vm,database,rag,ingestion}.json
  node-exporter.service
  collect-service-metrics.sh
backend/src/observability.py
```

Compose must pin reviewed image versions/digests, mount configurations read-only, set restart policies and rotating logs, apply memory limits, and mount persistent data paths with correct ownership. Keep credentials outside Git. Configure Prometheus and Alertmanager loopback listeners explicitly; host networking does not provide network isolation. Do not give Prometheus or Grafana the Docker socket.

Illustrative `prometheus.yml` for the initial required services:

```yaml
global:
  scrape_interval: 30s
  scrape_timeout: 10s
  evaluation_interval: 30s
  external_labels:
    environment: production
    site: vault

rule_files:
  - /etc/prometheus/rules/*.yml

alerting:
  alertmanagers:
    - static_configs:
        - targets: ["127.0.0.1:9093"]

scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ["127.0.0.1:9090"]
  - job_name: node
    static_configs:
      - targets: ["127.0.0.1:9100"]
  - job_name: vault
    static_configs:
      - targets: ["127.0.0.1:9101"]
  - job_name: postgres
    static_configs:
      - targets: ["127.0.0.1:9187"]
  - job_name: vault-health
    scrape_interval: 60s
    scrape_timeout: 25s
    metrics_path: /probe
    params:
      module: [vault_health]
    static_configs:
      - targets: ["http://127.0.0.1:8000/api/health"]
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: "127.0.0.1:9115"
```

Add self-monitoring targets for Grafana, Alertmanager, and exporters as enabled. Add cAdvisor's `127.0.0.1:8080` target only after validating its access and overhead.

The matching `blackbox.yml` module checks the current health response contract; its longer timeout accommodates potentially slow health checks:

```yaml
modules:
  vault_health:
    prober: http
    timeout: 20s
    http:
      method: GET
      valid_status_codes: [200]
      fail_if_body_not_matches_regexp:
        - '"status"\s*:\s*"ok"'
```

This checks reported readiness, not a real generated answer. Use a low-frequency synthetic question with a dedicated test identity and a bounded cost budget if end-to-end verification is required. A separate tailnet monitor should also probe the external HTTPS path to cover Tailscale and whole-VM failures. [Blackbox exporter](https://github.com/prometheus/blackbox_exporter).

Provision Grafana's data source with the following file, and provision dashboard JSON through a dashboard provider pointing to its mounted dashboard directory:

```yaml
apiVersion: 1
datasources:
  - name: Vault Prometheus
    uid: vault-prometheus
    type: prometheus
    access: proxy
    url: http://127.0.0.1:9090
    isDefault: true
    editable: false
```

This URL assumes Grafana also uses host networking. Set `GF_SERVER_ROOT_URL` to its actual tailnet HTTPS URL including port 8443, set `GF_AUTH_ANONYMOUS_ENABLED=false` and `GF_USERS_ALLOW_SIGN_UP=false`, and supply the initial admin password through a protected secret. Version-control dashboards so the UI is reproducible. [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/).

## Dashboards and alerting

| Dashboard | Questions it should answer |
|---|---|
| Executive overview | Is the Vault available? Are answers succeeding? How long do users wait? Is ingestion current? What release is running? |
| VM and services | CPU saturation, memory against the guest/service limits, swap, disk space/inodes, I/O, network, unit failures, restarts, OOM events. |
| PostgreSQL | Connections against the configured maximum of 40, lock waits, deadlocks, transaction rate, database growth, cache activity, exporter health. |
| RAG and models | First token and full answer p50/p95, stage latency, Claude queue wait, embedding latency, errors and cancellation. |
| Ingestion and maintenance | ClickUp/Notion and weekly refresh freshness, failures, processed document counts, backup age, disabled versus failed jobs. |

For example, answer p95 is calculated from the proposed histogram:

```promql
histogram_quantile(0.95,
  sum by (le) (rate(vault_answer_duration_seconds_bucket[15m]))
)
```

Show request counts beside latency percentiles; sparse traffic can make p95 unstable. Dashboards must distinguish **no data**, a failed scrape, and a measured zero. Existing community dashboards can be starting points, but must be checked against actual exporter metric names and LXC visibility.

Use Prometheus rules plus Alertmanager as the single initial notification path. Alertmanager handles grouping, deduplication, silences, and receiver routing; Grafana visualizes the results. Configure an operations receiver, such as an approved Slack webhook, with secrets outside the repository. [Prometheus alerting overview](https://prometheus.io/docs/alerting/latest/overview/).

Suggested initial rules, to tune after observing real traffic:

| Condition | Starting policy |
|---|---|
| Target unavailable | `up == 0` for 2 minutes; also detect missing expected targets with `absent()` rules. |
| API reachable but unhealthy | `probe_success{job="vault-health"} == 0` for 2 minutes. |
| Database unavailable | Exporter `pg_up == 0` or exporter scrape failure for 2 minutes. |
| Capacity pressure | Guest memory above 85% for 10 minutes; service near its cgroup ceiling; disk/inodes below 15% warning and 5% critical. |
| Generation failures | More than 5% failed answers over 15 minutes, with at least 20 completed/error outcomes; report cancellations separately. |
| Latency regression | p95 full answer or queue wait exceeds an agreed baseline for 15 minutes, with a minimum sample count. |
| Ingestion / backup stale | Enabled connector exceeds two configured intervals plus runtime allowance; weekly sweep exceeds its next expected window; backup exceeds its actual schedule plus grace. Alert separately on never-succeeded jobs. |

Keep the existing [health monitor](../../ops/health-monitor.sh) until equivalent alert delivery is verified, then consolidate duplicate health notifications. Monitoring scrape health is distinct from application health: an exporter can run successfully while its database or API is failing.

## Capacity, persistence, and rollout

Reserve an initial **1–2 GB RAM and about 20 GB disk** for monitoring, subject to measurement. These are planning allowances, not measured requirements. The current major workload ceilings already total roughly 9 GB before the OS, interactive processes, Slack, and monitoring. Start with a 30-second scrape interval and a small collector/label set; benchmark alongside embedding and ingestion before accepting co-location. Move the central stack off the guest if it reduces workload headroom materially.

Configure a starting Prometheus retention policy of **15 days and 10 GB**, with the earlier limit determining retained history; verify the exact configuration syntax against the pinned release. Allocate additional space for the WAL, head blocks, compaction, and Grafana state: a TSDB retention limit is not a filesystem quota. Keep persistent data outside immutable application releases. Back up Grafana state and provisioned configuration; decide separately whether historical metric snapshots warrant backup. [Prometheus storage](https://prometheus.io/docs/prometheus/latest/storage/).

1. **Baseline and infrastructure:** confirm guest limits, free capacity, port availability, and exporter permissions; install Node Exporter and the isolated monitoring Compose project. Provision the overview, VM, and PostgreSQL dashboards.
2. **Vault instrumentation:** add and lock the Python dependency, implement bounded metrics and lifecycle handling, instrument streaming outcomes and existing timing events, and add connector/backup freshness tracking. Roll out through the existing release process.
3. **Alerts and operational verification:** configure receivers, verify firing and recovery, test an independent tailnet probe, then add cAdvisor if its access and overhead are acceptable.
4. **Tune after a representative week:** adjust latency thresholds, retention, collector scope, and resource limits. Document the monitoring owner, dashboard URL, receiver, and upgrade/rollback procedure.

Implementation acceptance should demonstrate: expected scrape targets are healthy; one controlled failed answer increments the application error counter even when SSE started with 200; degraded health fails its probe; restart/rollback preserves dashboards and metric history; disabled syncs do not cause stale-job alerts; exporter ports are inaccessible from the LAN/tailnet; a test alert reaches its receiver and resolves; and monitoring overhead fits the measured guest budget. Validate configurations with `docker compose config`, `promtool check config`, and `promtool check rules`, and test failure scenarios in staging or a maintenance window.

The resulting operating view connects user symptoms to causes: a slow answer can be traced to generation queueing, embedding pressure, retrieval/database latency, or guest resource saturation, while freshness and outcome metrics reveal failures that a green process status would miss.
