# Monitoring The Vault: how it works, and the code that makes it work

Written for an engineer who has not used Prometheus or Grafana before and who
will be reviewing or extending this code. It assumes you can read Python and
have seen a `docker compose` file, and assumes nothing else.

Read it in order. Part 1 is the idea, Part 2 is the code, Part 3 is the query
language, Part 4 is the dashboard, Part 5 is how to change things safely.

---

## Part 1: The idea

### 1.1 The problem this solves

The Vault already writes a `VaultTiming` log line for every expensive operation.
Those lines are excellent for one question: *what was slow in the run that just
happened?* You take a trace id, grep the log, and read the stages in order.

They are useless for a different question: *is the system slower this week than
last week?* Answering that from logs means parsing thousands of lines every time
you want to look. Nobody does it, so nobody knows.

Monitoring exists for the second kind of question. It trades detail for time:
it will never tell you what happened in one specific request, but it will tell
you what is happening across all of them, continuously, for as long as you keep
the data.

Both are worth having, so The Vault keeps both. The logs are unchanged. The
monitoring is built on top of them, as you will see in Part 2.

### 1.2 The four pieces

```
   ┌─────────────────────────────────────────── the Vault VM ──────────────┐
   │                                                                       │
   │   The Vault API                                                       │
   │   (python, one process)                                               │
   │      │                                                                │
   │      │ exports a text page of numbers                                 │
   │      ▼                                                                │
   │   127.0.0.1:9101/metrics ──────────┐                                  │
   │                                    │  "scrape": an HTTP GET,          │
   │   Node Exporter                    │   every 30 seconds               │
   │   (a small Go program)             │                                  │
   │      │                             │                                  │
   │      ▼                             ▼                                  │
   │   127.0.0.1:9100/metrics ───────► Prometheus (127.0.0.1:9090)         │
   │                                    │  stores every number it          │
   │                                    │  collected, with its timestamp   │
   │                                    ▼                                  │
   │                                  Grafana (127.0.0.1:3000)             │
   │                                    │  asks Prometheus questions,      │
   │                                    │  draws the answers               │
   └────────────────────────────────────┼──────────────────────────────────┘
                                        │ Tailscale HTTPS :8443
                                        ▼
                                  your browser
```

**The API** counts things about itself and keeps those counts in memory. It
serves them on a second port as a plain text page.

**Node Exporter** does the same job for the machine: CPU, memory, disks. It is a
separate program because the API has no business reading `/proc`, and because if
the API dies you still want to see the machine.

**Prometheus** is the part people find surprising. It is a *pull* system. The
API does not send anything anywhere. Prometheus holds the list of addresses to
visit, visits each one every 30 seconds, and writes down what it saw with a
timestamp. That list lives in [`prometheus.yml`](prometheus.yml) and is ten
lines long.

**Grafana** stores no metrics at all. It is a query client with charts. Every
panel you see is Grafana asking Prometheus a question, live, and drawing the
reply.

### 1.3 Why pull, and why it matters here

If the API pushed metrics somewhere, then an API that had crashed would look
exactly like an API that had nothing to report: silence either way.

Because Prometheus pulls, it always knows the difference. Every scrape produces
a synthetic metric called `up`, which is `1` when the target answered and `0`
when it did not. Prometheus generates this itself; no target ever reports its
own `up`. That is the first panel on the dashboard, and it is the one that tells
you the difference between "quiet" and "dead".

The catch, which you should say out loud whenever someone asks: `up` means the
metrics port answered. It does not mean consultants can get answers. A hung
retrieval that still serves `/metrics` reads as `up=1`. Scrape health is a floor,
not a guarantee.

### 1.4 The four metric types

Prometheus has four types. This project uses three, and deliberately not the
fourth.

**Counter**: a number that only ever goes up, and resets to zero when the
process restarts. `vault_answers_total` is a counter. You never read a counter's
raw value; a counter that reads 4,182 tells you nothing useful. You read its
*rate of change*, and PromQL's `rate()` handles the restart-to-zero case for
you, which is the whole reason counters are allowed to only go up.

**Histogram**: counts observations into buckets. `vault_answer_duration_seconds`
is a histogram. When one answer takes 12 seconds, the histogram adds 1 to every
bucket whose boundary is 12 or more. From those bucket counts you can estimate
any percentile later, without having stored a single individual duration. That
is the trade: you cannot recover "that one request took 47.3s", but you can ask
"what is p95 this week" cheaply and forever.

A histogram actually exports three things, and you will see all three in the
queries:

| Exported series | Meaning |
| --- | --- |
| `..._bucket{le="5"}` | how many observations were ≤ 5 seconds |
| `..._sum` | the total of all observed values |
| `..._count` | how many observations there were |

`_sum / _count` is the mean. `_bucket` is what percentiles are computed from.

**Gauge**: a number that goes up and down, like memory in use.
`process_resident_memory_bytes` is a gauge. You read a gauge's value directly.

**Summary**: computes percentiles in the process instead of in Prometheus.
Not used here; it cannot be aggregated across instances, which makes it the
wrong default.

### 1.5 Labels, and the one rule you must not break

A metric can carry labels, which are key/value pairs that split it into separate
series:

```
vault_answers_total{outcome="success"}    2481
vault_answers_total{outcome="error"}        73
vault_answers_total{outcome="cancelled"}    12
```

Each distinct combination of label values is a **separate time series**, stored
separately, forever, whether or not anything ever writes to it again.

So the rule is: **a label value must come from a small, closed set decided in
code.** Never from user input, never from a request, never from an id.

A label like `question="how do I create a workflow"` would mint a new series per
question. A thousand questions is a thousand series, each of them stored for the
full retention window and each of them making every query slower. This failure
is called a cardinality explosion, it is the most common way monitoring setups
die, and it is not gradual: the system is fine until it is not.

It is also, here, a confidentiality bug. FR-30 forbids confidential material in
logs, and a metric label is strictly worse than a log line because it persists
in a time-series database an operator browses casually.

Every label in this project is therefore drawn from a tuple declared in
[`metrics.py`](../../backend/src/observability/metrics.py): `OUTCOMES`,
`PATHS`, `STATUSES`, `STAGES`. There is a test that asserts this
(`test_no_label_can_carry_user_content`), and you should treat it as a
correctness test, not a style test.

---

## Part 2: The code, module by module

Four small files, about 120 lines together. Read them in this order.

### 2.1 `observability/metrics.py`: what is measured

This file declares the metric families and nothing else. No I/O, no HTTP, no
knowledge of Prometheus the server.

```python
class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.answers = Counter(
            "vault_answers_total", "Finished answer operations", ["outcome"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "vault_answer_duration_seconds", "Answer execution through stream cleanup",
            ["outcome", "path"], buckets=ANSWER_BUCKETS, registry=self.registry,
        )
        self.stages = Histogram(
            "vault_stage_duration_seconds", "One measured pipeline stage",
            ["stage", "status"], buckets=STAGE_BUCKETS, registry=self.registry,
        )
        ProcessCollector(registry=self.registry)
```

Five things in that block are deliberate and worth understanding.

**The answer duration carries `outcome` and `path`.** The PRD holds different
answers to different targets: p95 under 15 seconds for an internal answer, under
40 seconds for one that searched the web. One unlabelled histogram would mix
those two together with errors (often fast) and abandoned answers (cut short),
and its p95 could be compared with neither target. `path` is one of
`internal`, `deep_search` (the web was searched), `local` (the ClickUp, Notion
and attachment commands, which the PRD sets no target for) and `unknown` (the
answer ended before its route was decided). Section 2.3 shows where the value
comes from.

**A registry per instance, not the global default.** `prometheus_client` ships a
module-level `REGISTRY` that most tutorials use. Registering into it makes every
test share state with every other test, and makes a second `Metrics()` raise
"duplicate timeseries". Owning the registry means a test can build a private one
and assert exact numbers. Look at the test fixtures: every one of them does
exactly that.

**Custom buckets.** The library's default buckets top out around 10 seconds,
because the library assumes you are measuring a web request. An answer here can
take 85 seconds, which was measured, not guessed. With default buckets every
real answer would land in `+Inf` and every percentile would be meaningless.
`ANSWER_BUCKETS` runs to 600s and `STAGE_BUCKETS` starts at 50ms, because a fuse
step is milliseconds and a generation call is minutes and one set has to show
both. `ANSWER_BUCKETS` also has an edge at exactly 15 and 40, the two PRD
targets. A percentile is interpolated between edges, so without an edge at 15
the question "was p95 under 15 s" could only be answered with a guess between
10 and 30. With one, the share of answers under the target is an exact count:
`..._bucket{le="15"}` divided by `..._count`.

**Pre-created label values.**

```python
for outcome in OUTCOMES:
    self.answers.labels(outcome)
    for path in PATHS:
        self.duration.labels(outcome, path)
```

Calling `.labels(...)` without `.inc()` creates the series at zero. Without this,
a system that has never had an error exports no `outcome="error"` series at all,
and `rate()` over a series that does not exist is not zero; it is nothing, and
the panel is blank. A blank panel looks like a broken dashboard. Pre-creating
makes an idle system read as idle.

**`ProcessCollector`.** One line, and it gives you the API process's resident
memory, CPU seconds and open file descriptors, read from `/proc`. It matters on
this project specifically: the whole stack shares one small machine and memory
is [the top open risk](../../CLAUDE.md). Node Exporter tells you the VM is at
90% memory; this tells you whether the API is the reason. It is Linux-only and
exports nothing on a developer's Windows machine, which is expected.

Then the recording function:

```python
STAGE_SOURCES = {
    # event                stage label        duration field
    "retrieval":       ((  "retrieval",       "total_ms"),),
    "embedding":       ((  "embedding",       "total_ms"),),
    "claude_call":     ((  "claude_queue",    "queue_wait_ms"),
                        (  "claude_call",     "execution_ms")),
    "external_search": ((  "external_search", "total_ms"),),
    "parse_document":  ((  "parse_document",  "total_ms"),),
}


def observe_stage(self, event, record):
    sources = STAGE_SOURCES.get(event)
    if sources is None:
        return
    status = record.get("status")
    status = status if status in STATUSES else "error"
    for stage, field in sources:
        milliseconds = record.get(field)
        if isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool):
            self.stages.labels(stage, status).observe(milliseconds / 1000)
```

The mapping is a table rather than a list because a timing record does not
always call its duration `total_ms`, and because one record can be worth two
stages. Keeping that as data means `observe_stage` has no special cases in it.

Then the guards, one per way this could go wrong. **Every** timing line in the
backend reaches this function, so an event nobody asked for must cost almost
nothing: one dict lookup, then return. A record missing the field is skipped
rather than recorded as zero, which would drag the percentiles toward a duration
that never happened. An unrecognised status becomes `"error"` rather than
becoming a new label value, so a typo at one call site cannot mint a series that
never goes away. And `bool` is excluded explicitly because in Python `True` is
an `int`, and `expanded=True` is a real field on the `retrieval` line.

Note `/ 1000`. Prometheus convention is **base units always**: seconds, not
milliseconds; bytes, not megabytes. The Vault's logs are in milliseconds, so the
conversion happens here, at the boundary. Every metric name ends in its unit
(`_seconds`, `_bytes`, `_total`) so that the unit is never a guess.

### 2.2 `timing.py`: where the numbers come from

This is the part worth studying, because it is why the change is small.

Every expensive operation in the backend already calls `log_timing`, directly or
through the `timed` / `atimed` context managers. That was true before monitoring
existed; the module's own docstring called itself "the seam to replace" when
someone eventually wanted an exporter.

So the exporter hooks the seam rather than the call sites:

```python
_observers: list[Callable[[str, Mapping[str, Any]], None]] = []


def add_observer(observer):
    if observer not in _observers:
        _observers.append(observer)


def log_timing(event, **fields):
    ...
    logger.info("%s %s", EVENT_PREFIX, json.dumps(record, ...))

    for observer in _observers:
        try:
            observer(event, record)
        except Exception:
            logger.exception("Timing observer failed for event %s", event)
```

Four decisions in twenty lines:

**The dependency points the right way.** `timing.py` does not import
`observability`. It knows only that some callables want to see records.
`observability` imports `timing` and registers itself. If monitoring were
deleted tomorrow, `timing.py` would not change. This is dependency inversion,
and it is the difference between a seam and a tangle.

**The observer loop runs after the log call.** If an observer were to hang or
raise before the log, a broken metrics sink would take out the logging that
operators actually depend on. Order matters here and the comment in the source
says so.

**The `try` is not optional.** Telemetry must never fail the operation it
measures. It is also not a bare `pass`: a silently broken sink is worse than a
loud one, so it logs at ERROR and the next observer still runs. There is a test
for exactly this (`test_a_failing_observer_cannot_break_the_operation_or_the_log`).

**Registration is idempotent.** `add_observer` checks membership first. Without
that, a runtime that stopped and started (which happens on `uvicorn --reload`)
would register twice and count everything twice. Double-counted metrics are
particularly nasty because they look plausible.

The payoff: adding `retrieval`, `embedding`, `claude_call`, `claude_queue`,
`external_search` and `parse_document` to the dashboard required **zero changes**
in the retriever, the embedder, the Claude client or the parser. They were
already reporting. Adding a seventh stage is one line in `STAGES`.

### 2.3 `observability/instrumentation.py`: what "an answer" means

Counting answers sounds trivial and is not, because an answer can end in four
different ways and three of them are easy to get wrong.

The route is a streaming SSE generator. Consider what "finished" means:

1. The generator yields `done`. The answer worked.
2. The generator yields `error`. Something failed, but note the HTTP status was
   already `200`: the headers went out before the failure happened. A naive
   "count non-2xx responses" approach records this as a success.
3. The generator raises. Same problem.
4. **The user closes the browser tab mid-answer.** The generator is suspended at
   a `yield` and simply never resumes. Nothing returns, nothing raises in the
   route, and a naive counter never counts this request at all. It just
   evaporates.

The decorator handles all four by counting in a `finally`, which runs whenever
the generator closes, however it closes:

```python
def observe_answers(function):
    @wraps(function)
    async def observed(*args, **kwargs):
        started = time.perf_counter()
        observation = {"outcome": "cancelled", "path": "unknown"}
        token = _answer.set(observation)
        try:
            async with aclosing(function(*args, **kwargs)) as events:
                async for name, payload in events:
                    if name == "error":
                        observation["outcome"] = "error"
                    elif name == "done" and observation["outcome"] != "error":
                        observation["outcome"] = "success"
                    yield name, payload
        except asyncio.CancelledError:
            if observation["outcome"] != "error":
                observation["outcome"] = "cancelled"
            raise
        except GeneratorExit:
            raise
        finally:
            metrics.answers.labels(observation["outcome"]).inc()
            metrics.duration.labels(observation["outcome"], observation["path"]).observe(
                time.perf_counter() - started
            )
            _answer.reset(token)
    return observed
```

Read the details:

- **The default is `"cancelled"`, not `"success"`.** The outcome is pessimistic
  until something proves otherwise. A generator that is abandoned mid-flight
  never reaches any branch that changes it, so abandonment is what you get, which
  is the truth.
- **`done` cannot overwrite `error`.** The graph can emit an error and then a
  terminal `done`. Without `and observation["outcome"] != "error"` every failure
  would be recorded as a success. There is a test named after this exact case.
- **`GeneratorExit` is re-raised without marking a failure.** The non-streaming
  JSON route returns as soon as it sees `done`, which closes the generator and
  throws `GeneratorExit` into it. That is a normal, successful ending, and the
  outcome set a moment earlier stands.
- **`_answer` is a `ContextVar`,** not an attribute or a global. Several answers
  run concurrently in one process, and a context variable gives each async task
  its own view. A global here would have answers overwriting each other's
  outcomes under load, which is the kind of bug that only shows up in production.
- **The route is reported from inside, not read from the events.** The events an
  answer yields look the same whether or not the web was searched, so the
  decorator cannot tell. `_ask_events` in `api.py` tells it instead, through the
  same context variable:

  ```python
  def record_answer_path(path):
      observation = _answer.get()
      if observation is not None:
          observation["path"] = path if path in PATHS else "unknown"
  ```

  It calls this twice at most: with `local` at the start when the question is a
  `/clickup`, `/comments`, `/notion` or `/attachment` command, and when the
  `collect_missing` node finishes, with `deep_search` if anything is missing
  and `internal` if not. That is the same test `route_evaluation` applies to
  that node's result, read at the moment it applies, so the label cannot
  disagree with the route the graph took. A value outside `PATHS` becomes
  `unknown` rather than a new series, and a call outside an answer does
  nothing.

Then the last hole, which is the subtlest:

```python
class AnswerStreamingResponse(StreamingResponse):
    async def stream_response(self, send):
        async def observed_send(message):
            try:
                await send(message)
            except (OSError, asyncio.CancelledError):
                observation = _answer.get()
                if observation is not None and observation["outcome"] != "error":
                    observation["outcome"] = "cancelled"
                raise
        async with aclosing(self.body_iterator):
            await super().stream_response(observed_send)
```

When the client disappears, the failure surfaces as an `OSError` on the *write*,
inside Starlette, not inside our generator. Wrapping `send` catches it there and
marks the outcome; wrapping the iterator in `aclosing` guarantees the suspended
generator is closed so its `finally` actually runs. Without this, a disconnect
leaks a suspended generator and is never counted.

If you only remember one thing from this file: **`finally` is the counter, and
everything else is deciding what to write in it.**

### 2.4 `observability/runtime.py`: starting and stopping

```python
class MetricsRuntime:
    async def start(self):
        if self.settings.enabled and self.server is None:
            try:
                self.server, self.thread = start_http_server(
                    self.settings.port, addr=self.settings.host, registry=metrics.registry,
                )
            except OSError as exc:
                logger.error("Metrics listener could not bind %s:%s (%s). ...", ...)
                return
            self.observer = metrics.observe_stage
            timing.add_observer(self.observer)
```

`start_http_server` runs a tiny HTTP server on its own thread. It is separate
from FastAPI on purpose: the metrics endpoint must answer even when the
application's own routes are busy or broken, which is precisely when you want to
look at it. It also means metrics are never exposed on the public API surface.

The port binds **before** the observer registers, so a failure (an occupied
port, usually) leaves nothing registered behind it. `close()` unsubscribes the
exact callable it subscribed, held on `self`, so a restart is symmetric.

A failed bind is logged at ERROR and the API carries on without metrics. It
used to raise, which failed the startup, and under systemd's `Restart=always`
that is a crash loop in which nobody gets an answer: telemetry would have taken
down the thing it measures. It is not silent now either. The journal says what
happened, and Prometheus shows the `vault` target down on the scrape-health
panel until the port is free and the API restarts.

Both halves are switched by one setting. `METRICS_ENABLED=false` means nothing is
collected and nothing is served, rather than counters quietly accumulating with
no way to read them.

Wiring, in [`api.py`](../../backend/src/api.py):

```python
metrics_runtime = MetricsRuntime()


@app.on_event("startup")
async def start_metrics() -> None:
    await metrics_runtime.start()


@app.on_event("shutdown")
async def stop_metrics() -> None:
    await metrics_runtime.close()
```

Constructing at import reads and validates `METRICS_*` immediately, so a bad
value stops the process instead of starting an API nobody can scrape. That is
the fail-closed convention the rest of this codebase follows. The two cases are
treated differently on purpose: a bad setting is a mistake in a file, the same
on every start, and caught by the first deploy; an occupied port is a condition
of the machine at that moment, and not a reason to refuse answers.

### 2.5 `config.py`: why the settings are so strict

```python
if not ip_address(host).is_loopback:
    raise ValueError("METRICS_HOST must be a literal loopback address")
```

The metrics page is unauthenticated. Anyone who can reach that port can read it.
On the VM that is fine, because `127.0.0.1` cannot be reached from off the
machine, and Prometheus runs on the same host. `METRICS_HOST=0.0.0.0` would publish
it to the tailnet, so the code refuses rather than trusting the deployer.

`ip_address()` also rejects hostnames, deliberately. `localhost` can resolve to
something other than loopback depending on `/etc/hosts`, and "probably loopback"
is not a security property.

---

## Part 3: PromQL, enough to read the dashboard

PromQL is the query language. You need about six ideas.

**A selector picks series.** `vault_answers_total` selects all of them.
`vault_answers_total{outcome="error"}` narrows by label. `=~` is a regex match,
`!=` and `!~` negate.

**`rate()` turns a counter into a per-second rate**, over a window you give it:

```promql
rate(vault_answers_total[5m])
```

"Average answers per second over the last five minutes." It needs at least two
samples in the window; with a 30-second scrape, a window under about 2 minutes
is fragile, which is why every window here is 5m or more. `rate()` also handles
a process restart resetting the counter to zero, which is why you must never
subtract counter values by hand.

**`increase()` is the same thing in absolute terms.** `increase(x[15m])` is
roughly `rate(x[15m]) * 900`. It is friendlier for "how many in the last 15
minutes" and, because of how Prometheus extrapolates to the window edges, it can
return a non-integer like `1.03` for a single event. That is expected. It is an
estimate, not a count.

**`sum by (label)` aggregates and keeps one label:**

```promql
sum by (outcome) (increase(vault_answers_total[15m]))
```

One line per outcome. Drop `by (outcome)` and you get one line total.

**`histogram_quantile` estimates a percentile from buckets:**

```promql
histogram_quantile(0.95, sum by (le) (rate(vault_answer_duration_seconds_bucket[5m])))
```

Read it inside out: `rate(..._bucket[5m])` gives how fast each bucket is filling;
`sum by (le)` merges across every other label while keeping the bucket boundary
`le`, which the function requires; `histogram_quantile(0.95, ...)` reads the
p95 off that curve.

That example merges every route and every outcome into one curve, which is the
number you should not compare with a target. The dashboard keeps `path` in the
`by` and selects only successful answers, so each route gets its own line:

```promql
histogram_quantile(0.95,
  sum by (path, le) (rate(vault_answer_duration_seconds_bucket{outcome="success"}[5m])))
```

Two honest caveats to have ready: the result is interpolated within a bucket, so
its precision is the bucket width (which is why there are edges at exactly 15
and 40 seconds), and p95 computed from a handful of answers is noise, not a
performance benchmark.

**Division for percentages:**

```promql
100 * sum(rate(vault_answers_total{outcome="error"}[5m]))
    / sum(rate(vault_answers_total{outcome=~"success|error"}[5m]))
```

The denominator deliberately excludes `cancelled`. A user closing their tab is
not a system failure, and counting it as one would make a busy afternoon look
like an outage.

When both sides are zero the result is `NaN` and the panel shows "No data". That
is correct: with no traffic there is no failure percentage to report. Do not
"fix" it with `or vector(0)`, which would draw a confident green zero for a
system that might be completely dead.

---

## Part 4: The twelve panels

Open **Dashboards → Vault → Vault lightweight monitoring**. Three rows.

### Row 1 and 2: is it working, and how fast

| Panel | Query | What it tells you |
| --- | --- | --- |
| Scrape health | `up{job=~"vault\|node"}` | 1 = that target answered. Two lines, both should sit at 1. |
| Answers in the last 15 minutes | `sum by (outcome) (increase(vault_answers_total{job="vault"}[15m]))` | Volume, split by how they ended. |
| Answer rate | `sum(rate(vault_answers_total{job="vault"}[5m]))` | Load, per second. Small numbers are normal for 3 to 5 users. |
| Answer failure percentage | error rate ÷ (success + error) rate | The headline reliability number. |
| Average answer duration by route | `_sum` rate ÷ `_count` rate, successful answers, `by (path)` | Typical answer per route. One very slow answer drags it. |
| p95 answer duration by route | `histogram_quantile(0.95, sum by (path, le) (...{outcome="success"}))` | The slow tail per route. The dashed lines are the PRD targets: compare `internal` with 15s and `deep_search` with 40s. `local` has no target. |

Both duration panels count successful answers only. An error is often fast and
an abandoned answer is cut short, so either would flatter the tail; they are
counted, and their durations are still in the histogram under their own
`outcome`, but they are not what a consultant waited for.

Mean and p95 are both shown on purpose. The mean tells you the common case; p95
tells you what the unlucky one in twenty gets. A system can have a fine mean and
an unacceptable p95, and only the second one loses a client call.

### Row 3: where the time goes

This row is the RAG pipeline itself, and it is what you use when the duration
panels say "slow" and you need to know "slow *where*".

| Panel | Query | What it tells you |
| --- | --- | --- |
| p95 stage duration | `histogram_quantile(0.95, sum by (stage, le) (rate(vault_stage_duration_seconds_bucket{job="vault"}[5m])))` | One line per stage. The tallest line is your bottleneck. |
| Stage failure percentage | `error` and `timeout` rate ÷ total rate, `by (stage)` | Which stage is failing, not merely that an answer failed. A stage cancelled because the person left is not a failure, the same rule as the answer failure panel. |
| API process memory | `process_resident_memory_bytes{job="vault"}` | This process's share of a small machine. The API process only: the Claude CLI subprocesses share the unit's `MemoryMax=2500M` but are not in this number, so for headroom against that limit read `systemctl status vault-api`. |

The six stages and what they mean:

| Stage | What it covers |
| --- | --- |
| `retrieval` | Hybrid search end to end: embed, expand, semantic, keyword, fuse. |
| `embedding` | One Ollama embedding of the question. A subset of `retrieval`. |
| `claude_queue` | `queue_wait_ms` of a `claude_call` record: waiting for the single generation slot. Large here means contention, not slowness. |
| `claude_call` | `execution_ms` of the same record: the generation itself, once it has the slot. |
| `external_search` | The public web fallback. |
| `parse_document` | Reading a PDF, Word, spreadsheet or text file: an uploaded report, a file `/attachment` opens, review intake, and the ClickUp poll's fallback parser. The last one runs in the background, so this stage is not purely request time. |

`claude_queue` and `claude_call` come from **one** `claude_call` timing record,
read through two different fields. That record reports `queue_wait_ms` and
`execution_ms` separately, and its `total_ms` is the two added together, so
`STAGE_SOURCES` deliberately reads the two parts rather than the total. Reading
`total_ms` as well would count the wait twice.

The split is the most useful distinction on the dashboard. One machine
serialises generation, so the honest answer to "why was that slow" is often "it
was not slow, it was third in line".

A measured example, from one real answer during the integration run for this
change:

```
answer total         135.4 s
  claude_call        149.9 s   over 7 calls: plan, evaluate, generate, review
  claude_queue         0.0 s   over 7 calls: nothing ever waited
  retrieval           44.0 s   over 2 calls
    embedding         14.9 s   part of retrieval, not extra
  external_search     12.9 s   over 3 calls
```

Two things there look wrong and are not, and you should be able to explain both.

`claude_call` exceeds the answer's own duration because several Claude calls run
concurrently. These are sums of time spent, not spans on a timeline; they tell
you where effort goes, not what was on the critical path. For the critical path
of one specific run, go back to the `VaultTiming` logs and its trace id.

`claude_queue` is `0.0` across seven calls, and that is a real measurement, not
missing data. One user, no contention, nothing waited. The panel draws a flat
zero line rather than "No data", which is exactly how you tell "measured and
idle" from "not measured". When that line lifts off zero under concurrent users,
the fix is a queue or a second machine, not a faster model, and no single
"generation took 90s" number could have told you that.

### Row 4: the machine

CPU, RAM and disk from Node Exporter. Two things to say when asked:

The disk query excludes `tmpfs`, `devtmpfs`, `overlay`, `squashfs` and the
`/run` and `/var/lib/docker` mount points. Without that you get a dozen lines of
container layers and RAM-backed filesystems, all at meaningless percentages.

If this VM is a Proxmox LXC guest, check the numbers against the guest's own
allocation before quoting them. An LXC guest shares the host kernel, and
depending on LXCFS the collector may report the *host's* CPU and memory. The
[README](README.md#proxmox-lxc-validation) has the commands. Never weaken guest
isolation to make a panel look right.

---

## Part 5: Changing it safely

### 5.1 Adding a stage

One line in `STAGE_SOURCES` in
[`metrics.py`](../../backend/src/observability/metrics.py): the event name the
call site already passes to `log_timing`, the stage label you want on the
dashboard, and the field of that record holding the duration in milliseconds.
Nothing else. The observer is already receiving that record and discarding it.

Check the field name against the call site rather than assuming `total_ms`. That
assumption is what made the first version of this code export a `claude_queue`
stage that could never have a value, because the record it read calls its
duration `queue_wait_ms`.

Then run `uv run --project backend python ops/validate_dashboard.py`, add a panel
if it deserves one, and
add the stage to the table in Part 4 of this guide.

### 5.2 Adding a metric

Ask three questions first.

*Is it a counter, a gauge or a histogram?* Counter for things that happen, gauge
for things that are, histogram for how long things take.

*What are the labels, and is every value from a closed set in code?* If you
cannot write down the complete list of values, you do not have a label; you have
a log line.

*Does the name end in its unit?* `_seconds`, `_bytes`, `_total`. Base units.

Then declare it in `Metrics.__init__`, pre-create its label combinations, and
write the test that asserts it starts at zero.

### 5.3 What CI checks, and what it cannot

```bash
uv run --project backend python ops/validate_dashboard.py   # panels name real metrics
docker compose -f compose.observability.yml config  # the Compose file parses
promtool check config .../prometheus.yml            # the scrape config is valid
pytest backend/tests/unit/test_metrics.py \
       backend/tests/integration/test_metrics_endpoint.py \
       backend/tests/integration/test_stream_metrics.py \
       backend/tests/integration/test_stage_metrics.py \
       backend/tests/integration/test_answer_path_metrics.py
```

`validate_dashboard.py` exists for one specific failure. If you rename a metric
and forget the dashboard, **nothing anywhere reports an error**. Grafana asks for
a series that does not exist, Prometheus says "no data", and the panel goes
blank, which looks exactly like an idle system. Nobody notices for a week. The
validator reads every panel query, extracts the metric names, and fails the build
if one of them is not exported by the registry or if a `job=` filter names a
scrape job `prometheus.yml` does not define. It imports the real registry rather
than keeping its own list of names, because a list kept here would drift from
the code, which is the exact failure it exists to catch. That is why it runs
under `uv`: it needs the backend's dependencies.

What CI cannot check: that Grafana renders, that the VM has the memory, that
Node Exporter's numbers describe the guest rather than the host, or that the
dashboard is actually useful. Those are deployment checks, and
[SETUP.md](SETUP.md) has them.

### 5.4 Running the whole thing locally

The monitoring Compose file uses `network_mode: host`, which is Linux-only.
On macOS or Windows, run the API from `backend/.venv` with `METRICS_ENABLED=true`
and point a Prometheus container at `host.docker.internal:9101` instead of
`127.0.0.1:9101`. Everything else (the dashboard JSON, the Grafana provisioning,
the panel queries) works unchanged.

Then:

```bash
curl -s http://127.0.0.1:9101/metrics | grep '^vault_'
curl -s http://127.0.0.1:9090/api/v1/targets | jq '.data.activeTargets[] | {job: .labels.job, health}'
```

### 5.5 Things that would be wrong

- A label carrying a question, an answer, a document id, a user or a trace id.
- Pushing metrics instead of being scraped, which loses the `up` signal.
- Reading a counter's raw value instead of its `rate()`.
- `or vector(0)` on a failure-percentage panel, which draws a green zero for a
  dead system.
- Default histogram buckets on operations that take minutes.
- One latency percentile across routes or outcomes that the PRD holds to
  different targets.
- Instrumenting a call site directly when `log_timing` already runs there.
- Treating `up == 1` as proof that answers work.

---

## Appendix: vocabulary

| Term | Meaning |
| --- | --- |
| **Target** | An address Prometheus scrapes. Here: `vault` and `node`. |
| **Scrape** | One HTTP GET of a target's `/metrics`, every 30s. |
| **Series** | One metric plus one exact set of label values, over time. |
| **Cardinality** | How many series a metric has. Keep it small and bounded. |
| **Counter** | Only goes up; reset on restart. Read with `rate()`. |
| **Gauge** | Goes up and down. Read directly. |
| **Histogram** | Bucketed observations; percentiles computed at query time. |
| **`up`** | Synthetic per-target metric: 1 = the scrape succeeded. |
| **Exporter** | A program that exposes something else's metrics, e.g. Node Exporter. |
| **Provisioning** | Grafana config as files on disk rather than clicks in the UI. |
| **Retention** | How long Prometheus keeps data. Here 7 days or 5GB. |
