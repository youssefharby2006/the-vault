# Observability

Tier 3. Partial: health, structured logs and Prometheus metrics exist; there is
no tracing and no quality measurement in production.

Code: `backend/src/timing.py`, `backend/src/logging_config.py`,
`backend/src/orchestration/state_logging.py`,
`backend/src/observability/`, `ops/observability/`.

## Health

`GET /api/health`, no authentication. Every field is listed in
[operations.md](../operations.md#health-and-readiness). Two design points worth
repeating:

- A loop that is enabled but not running reports `enabled-but-stopped`, not
  `disabled`. From the outside those look identical, and the difference is that
  documents are quietly not arriving.
- Generation health for the Claude backend runs `claude auth status`, not just
  a `which`, so an expired login turns the endpoint amber instead of leaving it
  green while every question fails.

## Logs

Console through uvicorn plus a rotating file at `LOG_DIR/vault.log`, 10 MB with
five backups. `LOG_LEVEL` defaults to `INFO`.

`APPLICATION_LOGGERS` in `logging_config.py` names the packages that get the
file handler: `uvicorn.error`, `auth`, `clickup`, `conversations`, `db`,
`ingestion_pipeline`, `notion`, `refresh`. Named packages rather than the root
logger, so httpx does not log a line for every one of two thousand conditional
requests. A module logging through `getLogger(__name__)` outside those packages
goes to the console only.

Three greppable prefixes:

| Prefix | Source | Contents |
|---|---|---|
| `VaultTiming` | `timing.py` | One JSON payload per measured operation |
| `VaultState` | `state_logging.py` | A state snapshot after each node, counts rather than content |
| `VaultQuery` | `state_logging.py` | The per-query summary FR-29 asks for |

A `VaultTiming` line looks like:

```
VaultTiming {"trace_id":"9f2ac1","flow":"review","event":"claude_call",
             "purpose":"document_analysis","queue_wait_ms":41210,
             "execution_ms":18320,"total_ms":59530,"status":"ok"}
```

Covered: both graphs stage by stage, every Claude process split into waiting
and working, every Ollama generation and embedding, retrieval broken into its
four parts, external search, document parsing, review intake and external
ingestion.

### Correlation

`set_trace(trace_id, flow)` binds a 12-character id and a flow to the current
context. Context propagates into async tasks, into the LangGraph worker thread
for synchronous nodes, and through `asyncio.to_thread`. It does not propagate
into a bare `threading.Thread`, where the flow is reported as given and the
trace id as `-`, which is honest rather than wrong. The ingestion thread pool
is the one place that happens.

Flows: `ask`, `review`, `upload`, `startup`, `ingest`. Background indexing
reuses the question's trace id, so the two can be joined.

### What is never written

No prompt, no question, no answer, no document text, no file name, no client
name, no exception message. Operations are identified by things the backend
minted itself: a document by content hash, a segment by position, sizes as
counts of characters. Failures are identified by exception class, because a
message is the one field an exception carries that routinely quotes the
document that produced it. FR-30 makes no exception for telemetry.

## Metrics

`observability/metrics.py` defines three families and nothing else, plus the
process collector that prometheus_client gets from the kernel for free:

| Metric | Answers |
|---|---|
| `vault_answers_total{outcome}` | Did the answer work? `success`, `error`, `cancelled` |
| `vault_answer_duration_seconds{outcome,path}` | How long, on which route? `internal`, `deep_search`, `local`, `unknown` |
| `vault_stage_duration_seconds{stage,status}` | Which part took the time or failed |

Stages come from an explicit allowlist mapping a `log_timing` event to a label
and a duration field: `retrieval`, `embedding`, `claude_queue`, `claude_call`,
`external_search`, `parse_document`. One `claude_call` record produces two
stages, because the wait for a generation slot and the execution are different
diagnoses; its own `total_ms` is the sum and would count the wait twice.

Answer duration buckets include edges at 15 and 40 seconds, the two PRD p95
targets, so the share of answers under a target is an exact count rather than
an interpolation.

**Cardinality is the thing to be careful with.** Every distinct label value is
a stored series forever, so `outcome`, `path` and `status` are closed sets,
`stage` is the allowlist, and no label ever carries a question, an answer, a
document, a user or a trace id.

Adding a stage is one line in `STAGE_SOURCES` and needs no change at the call
site, because `timing.add_observer` sees every timed operation.

### Serving

Metrics are served on their own loopback socket, not on a route, so they start
and stop independently of everything startup brings up and stay reachable while
the graph is still warming. `METRICS_HOST` must be a literal loopback address
and `METRICS_PORT` defaults to 9101. Both are validated at import: a bad value
stops the process rather than starting an API nobody can scrape.

A listener that cannot bind is logged at ERROR and the API starts without
metrics. Telemetry must not take down the thing it measures, and under
`Restart=always` a raise here would be a crash loop. It is not silent either:
the log says so and Prometheus reports the target down.

`METRICS_ENABLED=false` switches off both collection and serving, so "metrics
off" means nothing accumulates rather than counters nobody can read.

## The monitoring stack

`ops/observability/` holds Prometheus, Grafana and Node Exporter configuration,
started with `compose.observability.yml`. One dashboard shows answer outcomes,
answer latency against its target, stage breakdown and host resources. CI
validates the Prometheus config with `promtool` and the dashboard with
`ops/validate_dashboard.py`.

See [ops/observability/README.md](../../ops/observability/README.md) and
[ops/observability/SETUP.md](../../ops/observability/SETUP.md).

## Not covered

No distributed tracing. No measurement of answer faithfulness, citation
validity, abstention or routing accuracy in production; those exist only as
targets in [CLAUDE.md](../../CLAUDE.md) and as the offline harness in
[retrieval-evaluation.md](retrieval-evaluation.md).
