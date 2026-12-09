"""Own the metrics listener and the timing subscription for one API process.

Both halves are switched by the same METRICS_ENABLED setting, so "metrics off"
means nothing is collected and nothing is served, rather than counters that
quietly accumulate with no way to read them.
"""
import asyncio
import logging

from prometheus_client import start_http_server

import timing
from config import MetricsSettings
from observability.metrics import metrics

logger = logging.getLogger("uvicorn.error")


class MetricsRuntime:
    def __init__(self, settings=None):
        self.settings = settings or MetricsSettings.from_env()
        self.server = self.thread = None
        # Held rather than looked up again, so close() unsubscribes exactly
        # what start() subscribed even if the module singleton was replaced.
        self.observer = None

    async def start(self):
        """Serve /metrics and begin recording stages. Safe to call twice.

        A listener that cannot bind, an occupied port above all, is logged at
        ERROR and the API starts without metrics. Raising here would fail the
        startup, and under systemd's Restart=always that is a crash loop in
        which nobody gets an answer: telemetry must not take down the thing it
        measures. It is not silent either: the log says so, and Prometheus
        reports the `vault` target down. A bad setting is a different matter
        and still stops the process, from MetricsSettings.from_env at import.
        """
        if self.settings.enabled and self.server is None:
            # Bind the port before subscribing, so a failure leaves nothing
            # registered behind it rather than a half-started runtime.
            try:
                self.server, self.thread = start_http_server(
                    self.settings.port, addr=self.settings.host, registry=metrics.registry,
                )
            except OSError as exc:
                logger.error(
                    "Metrics listener could not bind %s:%s (%s). The API is "
                    "serving without metrics; Prometheus will show the vault "
                    "target down until the port is free and the API restarts.",
                    self.settings.host, self.settings.port, exc,
                )
                return
            self.observer = metrics.observe_stage
            timing.add_observer(self.observer)

    async def close(self):
        """Stop serving and unsubscribe. Safe to call twice, or before start."""
        if self.observer is not None:
            timing.remove_observer(self.observer)
            self.observer = None
        if self.server is not None:
            await asyncio.to_thread(self.server.shutdown)
            self.server.server_close()
            await asyncio.to_thread(self.thread.join, 2)
            self.server = None
