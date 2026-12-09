"""Polling the gateway: skip an unchanged snapshot, overlap the cursor (2026-09-22).

The gateway is a nightly snapshot. A routine poll that finds the snapshot the
last complete poll read must do nothing, and one that finds a new snapshot must
re-list a day behind the cursor, because a task edited during the mirror's
crawl arrives a night late with an older `date_updated`. No network, no
database: the cursor table is a dict and `process_task` is faked.
"""

from __future__ import annotations

import httpx
import pytest

from clickup import config, sync
from clickup.model import Task

from test_clickup_gateway import client_for, routed, listing_task
from test_clickup_model import task_payload

HOUR = 3_600_000


def task(identifier, updated=1000):
    return Task.parse(task_payload(id=identifier, date_updated=str(updated)))


class SnapshotClient:
    """A source with a snapshot marker, like the gateway."""

    def __init__(self, tasks, marker):
        self.tasks = tasks
        self.marker = marker
        self.listed = 0

    def snapshot_marker(self):
        return self.marker

    def finished_tasks_since(self, cursor, *, limit=None, keep=None):
        self.listed += 1
        return [t for t in self.tasks if t.date_updated > cursor]

    def close(self):
        pass


@pytest.fixture
def cursors(monkeypatch):
    """The cursor table as a dict, and the pass without its database."""
    table: dict[str, int] = {}
    monkeypatch.setattr(sync.config, "require_credentials", lambda: None)
    monkeypatch.setattr(sync.config, "GATEWAY_SKIP_UNCHANGED", True)
    monkeypatch.setattr(sync.inventory, "read_cursor", lambda name: table.get(name, 0))
    monkeypatch.setattr(
        sync.inventory, "write_cursor", lambda name, position: table.__setitem__(name, position)
    )
    catch_ups: list[int] = []
    monkeypatch.setattr(sync, "_catch_up", lambda client, report, stop: catch_ups.append(1))
    outcome: dict[str, bool] = {}

    def process(task, client, report, parent_names, *, stop=None):
        settled = outcome.get(task.id, True)
        if not settled:
            report.errors.append(f"{task.id}: boom")
        return settled

    monkeypatch.setattr(sync, "process_task", process)
    return table, catch_ups, outcome


class TestUnchangedSnapshot:
    def test_a_second_poll_on_the_same_snapshot_does_nothing(self, cursors):
        table, catch_ups, _ = cursors
        client = SnapshotClient([task("a", 5000)], marker=111)

        first = sync.sync_once(client)
        assert not first.snapshot_unchanged and client.listed == 1 and catch_ups == [1]
        assert table[config.GATEWAY_SNAPSHOT_CURSOR] == 111

        second = sync.sync_once(client)
        assert second.snapshot_unchanged
        assert client.listed == 1, "no listing"
        assert catch_ups == [1], "no sweeps either"
        assert "nothing to do" in second.summary()

    def test_a_new_snapshot_is_polled(self, cursors):
        table, catch_ups, _ = cursors
        client = SnapshotClient([task("a", 5000)], marker=111)
        sync.sync_once(client)
        client.marker = 222
        client.tasks.append(task("b", 9000))
        report = sync.sync_once(client)
        assert not report.snapshot_unchanged and client.listed == 2
        assert table[config.GATEWAY_SNAPSHOT_CURSOR] == 222

    def test_a_poll_with_a_failure_is_not_remembered(self, cursors):
        table, _, outcome = cursors
        outcome["a"] = False
        client = SnapshotClient([task("a", 5000)], marker=111)
        sync.sync_once(client)
        assert config.GATEWAY_SNAPSHOT_CURSOR not in table
        outcome["a"] = True
        again = sync.sync_once(client)
        assert not again.snapshot_unchanged and client.listed == 2, "retried in full"
        assert table[config.GATEWAY_SNAPSHOT_CURSOR] == 111

    def test_an_unknown_snapshot_always_polls(self, cursors):
        table, _, _ = cursors
        client = SnapshotClient([task("a", 5000)], marker=None)
        sync.sync_once(client)
        sync.sync_once(client)
        assert client.listed == 2
        assert config.GATEWAY_SNAPSHOT_CURSOR not in table

    def test_a_full_run_ignores_the_marker(self, cursors):
        table, _, _ = cursors
        table[config.GATEWAY_SNAPSHOT_CURSOR] = 111
        client = SnapshotClient([task("a", 5000)], marker=111)
        report = sync.sync_once(client, since=0)
        assert not report.snapshot_unchanged and client.listed == 1

    def test_a_source_without_snapshots_polls_as_before(self, cursors):
        """ClickUp's own API is live: no marker, every poll runs."""
        _, _, _ = cursors

        class Live(SnapshotClient):
            snapshot_marker = None

        client = Live([task("a", 5000)], marker=None)
        sync.sync_once(client)
        sync.sync_once(client)
        assert client.listed == 2

    def test_the_switch_turns_it_off(self, cursors, monkeypatch):
        monkeypatch.setattr(sync.config, "GATEWAY_SKIP_UNCHANGED", False)
        client = SnapshotClient([task("a", 5000)], marker=111)
        sync.sync_once(client)
        sync.sync_once(client)
        assert client.listed == 2


class TestTheMarker:
    def test_it_reads_last_sync_at(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "last_sync_at": 1790042833})

        with client_for(handler) as client:
            assert client.snapshot_marker() == 1790042833

    @pytest.mark.parametrize("body", [{"ok": True}, {"last_sync_at": "yesterday"}, {"last_sync_at": 0}])
    def test_a_missing_or_odd_marker_is_unknown(self, body):
        with client_for(lambda request: httpx.Response(200, json=body)) as client:
            assert client.snapshot_marker() is None

    def test_an_unreachable_gateway_is_unknown(self):
        with client_for(lambda request: httpx.Response(503)) as client:
            assert client.snapshot_marker() is None


class TestOverlap:
    def test_the_listing_starts_behind_the_cursor(self):
        """Edited during the crawl, arrived a night late with an older stamp."""
        cursor = 100 * HOUR
        tasks = [
            listing_task("late", updated=cursor - 2 * HOUR),
            listing_task("ancient", updated=cursor - 48 * HOUR),
            listing_task("new", updated=cursor + HOUR),
        ]
        with client_for(routed(tasks), overlap_ms=24 * HOUR) as client:
            got = {t.id for t in client.finished_tasks_since(cursor)}
        assert got == {"late", "new"}

    def test_from_zero_is_from_zero(self):
        with client_for(routed([listing_task("a", updated=5)]), overlap_ms=24 * HOUR) as client:
            assert [t.id for t in client.finished_tasks_since(0)] == ["a"]

    def test_the_default_comes_from_config(self, monkeypatch):
        from clickup.gateway import GatewayClient

        monkeypatch.setattr(config, "GATEWAY_OVERLAP_HOURS", 6)
        client = GatewayClient(key="vault_test", client=httpx.Client(base_url="https://gw.invalid"))
        assert client._overlap_ms == 6 * HOUR

    def test_an_overlapped_task_never_moves_the_cursor_back(self, cursors):
        table, _, outcome = cursors
        table[config.CURSOR_NAME] = 100 * HOUR
        outcome["late"] = False
        client = SnapshotClient([task("late", 99 * HOUR)], marker=None)
        client.finished_tasks_since = lambda cursor, **k: [task("late", 99 * HOUR)]
        sync.sync_once(client)
        assert table[config.CURSOR_NAME] == 100 * HOUR


class TestTheCapAndTheOverlap:
    """Found by review 2026-09-22: a cap filled by the overlap stalled the cursor."""

    def test_overlap_tasks_do_not_count_against_the_cap(self):
        cursor = 100 * HOUR
        behind = [listing_task(f"o{n}", updated=cursor - HOUR + n) for n in range(5)]
        ahead = [listing_task(f"n{n}", updated=cursor + HOUR + n) for n in range(5)]
        with client_for(routed(behind + ahead), overlap_ms=24 * HOUR) as client:
            got = client.finished_tasks_since(cursor, limit=3)
        ids = [t.id for t in got]
        assert [i for i in ids if i.startswith("n")] == ["n0", "n1", "n2"], "3 past the cursor"
        assert len([i for i in ids if i.startswith("o")]) == 5, "the overlap is not capped"

    def test_a_complete_listing_with_overlap_is_not_called_truncated(self, cursors, monkeypatch):
        table, _, _ = cursors
        table[config.CURSOR_NAME] = 100 * HOUR
        tasks = [task(f"o{n}", 99 * HOUR + n) for n in range(5)] + [task("new", 101 * HOUR)]
        client = SnapshotClient(tasks, marker=None)
        client.finished_tasks_since = lambda cursor, **k: list(tasks)
        report = sync.sync_once(client, max_tasks=3)
        assert not report.truncated
        assert table[config.CURSOR_NAME] == 101 * HOUR, "the cursor moves past the new task"
