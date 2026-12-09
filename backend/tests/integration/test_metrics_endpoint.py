import asyncio
from dataclasses import replace
import socket
from urllib.request import urlopen

import timing
from config import MetricsSettings
from observability import runtime
from observability.metrics import Metrics


def test_listener_is_private_and_releases_port_on_shutdown(monkeypatch):
    monkeypatch.setattr(runtime, "metrics", Metrics())
    # Port zero is used only by this test to ask the OS for a free port.
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), port=0))
    async def scenario():
        await monitor.start()
        listener = monitor.server
        await monitor.start()
        assert monitor.server is listener
        host, port = listener.server_address[:2]
        assert host == "127.0.0.1"
        try:
            def scrape():
                with urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2) as response:
                    return response.read()
            text = await asyncio.to_thread(scrape)
            assert b'vault_answers_total{outcome="success"} 0.0' in text
            assert b"vault_answer_duration_seconds_bucket" in text
        finally:
            await monitor.close()
        assert not monitor.thread.is_alive()
        await monitor.close()
        await monitor.start()
        await monitor.close()
    asyncio.run(scenario())


def test_disabled_metrics_does_not_start_listener(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Disabled listener started")
    monkeypatch.setattr(runtime, "start_http_server", forbidden)
    monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), enabled=False))
    async def scenario():
        await monitor.start()
        await monitor.close()
    asyncio.run(scenario())


def test_occupied_port_is_logged_and_the_api_starts_without_metrics(monkeypatch):
    """Telemetry must not stop the API from answering, nor fail silently."""
    errors = []
    monkeypatch.setattr(
        runtime.logger, "error", lambda message, *args: errors.append(message % args)
    )
    monkeypatch.setattr(timing, "_observers", [])
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        monitor = runtime.MetricsRuntime(replace(MetricsSettings.from_env(), port=port))
        asyncio.run(monitor.start())
    assert monitor.server is None and monitor.observer is None
    # Nothing is collected that nobody can read.
    assert timing._observers == []
    assert len(errors) == 1 and f"127.0.0.1:{port}" in errors[0]
    asyncio.run(monitor.close())
