"""The poller's lifecycle inside the API process.

Starlette calls a synchronous `on_event("startup")` handler directly on the event
loop thread, so `asyncio.get_running_loop()` inside it succeeds. That is load
bearing and not obvious from reading the handler, so it is pinned here.
"""

from __future__ import annotations

import asyncio

import pytest

import api
from clickup import config as clickup_config


@pytest.fixture(autouse=True)
def clean_state():
    api.clickup_task = None
    api.clickup_stop = None
    yield
    api.clickup_task = None
    api.clickup_stop = None


async def never_returns(stop):
    await stop.wait()


class TestStartup:
    def test_disabled_starts_nothing(self, monkeypatch):
        monkeypatch.setattr(clickup_config, "ENABLED", False)
        asyncio.run(self._call())
        assert api.clickup_task is None

    @staticmethod
    async def _call():
        api._start_clickup_sync()

    def test_enabled_creates_the_task_from_a_sync_handler(self, monkeypatch):
        """The sync-handler-plus-get_running_loop combination, end to end."""
        monkeypatch.setattr(clickup_config, "ENABLED", True)
        monkeypatch.setattr(clickup_config, "require_credentials", lambda: None)
        monkeypatch.setattr(api, "run_clickup_sync", never_returns)

        async def scenario():
            api._start_clickup_sync()
            assert api.clickup_task is not None
            assert not api.clickup_task.done()
            api.clickup_stop.set()
            await api.clickup_task

        asyncio.run(scenario())

    def test_missing_credentials_is_loud_but_not_fatal(self, monkeypatch):
        """The Vault can still answer from the corpus it holds. Refusing to start
        over one connector would trade the product for a source."""
        monkeypatch.setattr(clickup_config, "ENABLED", True)

        def boom():
            raise RuntimeError("CLICKUP_TOKEN is not set")

        monkeypatch.setattr(clickup_config, "require_credentials", boom)
        asyncio.run(self._call())
        assert api.clickup_task is None

    def test_no_running_loop_is_survivable(self, monkeypatch):
        """Constructing the app outside a loop, as a test might."""
        monkeypatch.setattr(clickup_config, "ENABLED", True)
        monkeypatch.setattr(clickup_config, "require_credentials", lambda: None)

        api._start_clickup_sync()  # no asyncio.run around it
        assert api.clickup_task is None


class TestShutdown:
    def test_shutdown_asks_the_poller_to_stop(self, monkeypatch):
        monkeypatch.setattr(clickup_config, "ENABLED", True)
        monkeypatch.setattr(clickup_config, "require_credentials", lambda: None)
        monkeypatch.setattr(api, "run_clickup_sync", never_returns)
        monkeypatch.setattr(api, "retriever", None)

        async def scenario():
            api._start_clickup_sync()
            task = api.clickup_task
            await api.close_models()
            assert task.done()

        asyncio.run(scenario())

    def test_shutdown_without_a_poller_still_closes_the_retriever(self, monkeypatch):
        closed = {"n": 0}

        class Retriever:
            def close(self):
                closed["n"] += 1

        monkeypatch.setattr(api, "retriever", Retriever())
        asyncio.run(api.close_models())
        assert closed["n"] == 1
