"""The Notion poller's lifecycle inside the API process, mirroring ClickUp's."""

from __future__ import annotations

import asyncio

import pytest

import api
from notion import config as notion_config


@pytest.fixture(autouse=True)
def clean_state():
    api.notion_task = None
    api.notion_stop = None
    yield
    api.notion_task = None
    api.notion_stop = None


async def never_returns(stop):
    await stop.wait()


class TestStartup:
    def test_disabled_starts_nothing(self, monkeypatch):
        monkeypatch.setattr(notion_config, "ENABLED", False)
        asyncio.run(self._call())
        assert api.notion_task is None

    @staticmethod
    async def _call():
        api._start_notion_sync()

    def test_enabled_creates_the_task(self, monkeypatch):
        monkeypatch.setattr(notion_config, "ENABLED", True)
        monkeypatch.setattr(notion_config, "require_credentials", lambda: None)
        monkeypatch.setattr(api, "run_notion_sync", never_returns)

        async def scenario():
            api._start_notion_sync()
            assert api.notion_task is not None and not api.notion_task.done()
            api.notion_stop.set()
            await api.notion_task

        asyncio.run(scenario())

    def test_missing_credentials_is_loud_but_not_fatal(self, monkeypatch):
        monkeypatch.setattr(notion_config, "ENABLED", True)

        def boom():
            raise RuntimeError("NOTION_TOKEN is not set")

        monkeypatch.setattr(notion_config, "require_credentials", boom)
        asyncio.run(self._call())
        assert api.notion_task is None

    def test_no_running_loop_is_survivable(self, monkeypatch):
        monkeypatch.setattr(notion_config, "ENABLED", True)
        monkeypatch.setattr(notion_config, "require_credentials", lambda: None)
        api._start_notion_sync()
        assert api.notion_task is None


class TestShutdownAndHealth:
    def test_shutdown_asks_the_poller_to_stop(self, monkeypatch):
        monkeypatch.setattr(notion_config, "ENABLED", True)
        monkeypatch.setattr(notion_config, "require_credentials", lambda: None)
        monkeypatch.setattr(api, "run_notion_sync", never_returns)
        monkeypatch.setattr(api, "retriever", None)

        async def scenario():
            api._start_notion_sync()
            task = api.notion_task
            await api.close_models()
            assert task.done()

        asyncio.run(scenario())

    def test_health_reports_the_three_states(self, monkeypatch):
        monkeypatch.setattr(api, "model_server", None)
        monkeypatch.setattr(notion_config, "ENABLED", False)
        assert api.health()["notion_sync"] == "disabled"
        monkeypatch.setattr(notion_config, "ENABLED", True)
        assert api.health()["notion_sync"] == "enabled-but-stopped"
        assert "notion_retriever_loaded" in api.health()
