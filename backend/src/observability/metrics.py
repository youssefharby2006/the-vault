"""The metric families, with no user data and no unbounded labels.

Three questions, three families, and nothing else:

  * Did the answer work?          `vault_answers_total`
  * How long did an answer take,  `vault_answer_duration_seconds`
    on which route?
  * Which part of the pipeline    `vault_stage_duration_seconds`
    took that time, and which
    part failed?

Plus the API process itself (resident memory, CPU, file descriptors), which
prometheus_client collects from the kernel for free. It matters here because
the whole stack shares one small machine, and "the API is using more memory
than it did last week" is a question the VM-wide Node Exporter numbers cannot
answer for a single process.

Cardinality is the thing to be careful with: every distinct label value is a
separate stored series forever. So `outcome`, `path` and `status` are closed sets,
`stage` is the explicit STAGES allowlist below, and no label ever carries a
question, an answer, a document, a user or a trace id.
"""
from prometheus_client import CollectorRegistry, Counter, Histogram, ProcessCollector

#: Answer outcomes. Closed set: see observability.instrumentation.
OUTCOMES = ("success", "error", "cancelled")

#: Which route an answer took, because its latency target depends on it: the
#: PRD sets p95 under 15 s for an internal answer and under 40 s for one that
#: searched the web. `local` is the ClickUp, Notion and attachment commands,
#: which the PRD sets no target for. `unknown` is an answer that ended before
#: the route was decided. Closed set: see instrumentation.record_answer_path.
PATHS = ("internal", "deep_search", "local", "unknown")

#: Timing statuses. Closed set: see timing._classify and the call sites that
#: pass status= explicitly.
STATUSES = ("ok", "error", "timeout", "cancelled")

#: The pipeline stages worth a metric: which `timing.log_timing` event each one
#: reads, and which field of that record carries its duration in milliseconds.
#: Everything else the backend times stays in the logs, where an unbounded
#: number of one-off events costs nothing. Adding a stage is one line here and
#: needs no change at the call site, because timing.add_observer sees them all.
#:
#: One `claude_call` record produces two stages. It reports the wait for the
#: single generation slot and the execution separately, and on a machine that
#: serialises generation that distinction is the difference between "the model
#: is slow" and "it was third in line". Its own `total_ms` is the two added
#: together, so using it would count the wait twice.
STAGE_SOURCES = {
    # event                stage label        duration field
    "retrieval":       ((  "retrieval",       "total_ms"),),
    "embedding":       ((  "embedding",       "total_ms"),),
    "claude_call":     ((  "claude_queue",    "queue_wait_ms"),
                        (  "claude_call",     "execution_ms")),
    "external_search": ((  "external_search", "total_ms"),),
    "parse_document":  ((  "parse_document",  "total_ms"),),
}

#: Every stage label, which is what bounds the `stage` cardinality.
STAGES = tuple(
    stage for sources in STAGE_SOURCES.values() for stage, _ in sources
)

#: Answers run from milliseconds to several minutes on this hardware, so the
#: buckets are spread over that range rather than over the sub-second range
#: prometheus_client defaults to. 15 and 40 are the PRD's two p95 targets. A
#: percentile is interpolated between bucket edges, so without an edge at a
#: target "under 15 s" could only be estimated from somewhere between 10 and
#: 30; with one, the share of answers under it is an exact count.
ANSWER_BUCKETS = (.1, .5, 1, 2, 5, 10, 15, 30, 40, 60, 120, 300, 600)

#: Stages are finer-grained: a fuse is milliseconds where a claude_call is
#: minutes, and one set has to show both.
STAGE_BUCKETS = (.05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 120, 300)


class Metrics:
    """One registry, built fresh per instance so tests never share state."""

    def __init__(self):
        self.registry = CollectorRegistry()
        self.answers = Counter(
            "vault_answers_total", "Finished answer operations", ["outcome"],
            registry=self.registry,
        )
        # Labelled by outcome and path so the percentiles can be read against
        # the target that applies: a fast error or an abandoned answer is not
        # an internal answer that met its 15 s, and a web search is held to
        # 40 s rather than 15.
        self.duration = Histogram(
            "vault_answer_duration_seconds", "Answer execution through stream cleanup",
            ["outcome", "path"], buckets=ANSWER_BUCKETS, registry=self.registry,
        )
        self.stages = Histogram(
            "vault_stage_duration_seconds", "One measured pipeline stage",
            ["stage", "status"], buckets=STAGE_BUCKETS, registry=self.registry,
        )
        # Resident memory, CPU and open file descriptors for this process.
        # Linux only; on other platforms it simply exports nothing, and the
        # deployment target is Linux.
        ProcessCollector(registry=self.registry)

        # Prometheus cannot tell "no answers yet" from "this label was never
        # used", and rate() over a series that does not exist is not zero, it
        # is nothing. Naming the values up front makes an idle system read as
        # idle on the dashboard rather than as broken. Only ok and error are
        # pre-created for stages: those two are what the failure-percentage
        # panels divide, and timeout and cancelled are rare enough to be worth
        # seeing appear.
        for outcome in OUTCOMES:
            self.answers.labels(outcome)
            for path in PATHS:
                self.duration.labels(outcome, path)
        for stage in STAGES:
            for status in ("ok", "error"):
                self.stages.labels(stage, status)

    def observe_stage(self, event, record):
        """Record one finished stage. Registered with `timing.add_observer`.

        Every timing line in the backend arrives here, so the first line is the
        one that matters: an event nobody asked for costs a single dict lookup
        and nothing else.
        """
        sources = STAGE_SOURCES.get(event)
        if sources is None:
            return
        status = record.get("status")
        # An unrecognised status is folded into "error" rather than trusted as
        # a label value: a typo at one call site would otherwise mint a new
        # series that never goes away.
        status = status if status in STATUSES else "error"
        for stage, field in sources:
            milliseconds = record.get(field)
            # Not every line carries every field. A record without this one is
            # skipped rather than recorded as zero, which would drag the
            # percentiles toward a duration that never happened.
            if isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool):
                self.stages.labels(stage, status).observe(milliseconds / 1000)


metrics = Metrics()
