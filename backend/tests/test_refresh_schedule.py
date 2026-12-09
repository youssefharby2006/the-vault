"""The loop that decides when the sweep runs.

Untested until now, which mattered more than it looks: the scheduler is the
only thing that ever starts a pass in production, and the pass it starts
rewrites the index. The window function itself is covered in
test_refresh_policy.py; what is here is the loop around it.

No clock is waited on. `now` is injected by patching datetime, the tick is
driven to a single iteration by setting the stop event, and the sweep itself
is replaced, so nothing here touches the network or the corpus.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from refresh import config, schedule, sweep

SATURDAY = datetime(2026, 9, 5, 12, 0)
TUESDAY = datetime(2026, 9, 1, 12, 0)


@pytest.fixture
def cursor(monkeypatch):
    """The cursor table, in memory. Keyed by name like the real one."""
    store: dict[str, int] = {}
    monkeypatch.setattr(
        schedule.inventory, "read_cursor", lambda name, **k: store.get(name, 0)
    )
    monkeypatch.setattr(
        schedule.inventory,
        "write_cursor",
        lambda name, position, **k: store.__setitem__(
            name, max(position, store.get(name, 0))
        ),
    )
    return store


@pytest.fixture
def passes(monkeypatch):
    """Every sweep the loop starts, recorded rather than run."""
    started: list[object] = []

    def refresh_all(collections=None, *, deadline=None, stop=None):
        started.append(deadline)
        return [sweep.Report(collection="hubspot_docs")]

    monkeypatch.setattr(sweep, "refresh_all", refresh_all)
    return started


def at(monkeypatch, moment: datetime) -> None:
    """Pin the loop's clock."""

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    monkeypatch.setattr(schedule, "datetime", FrozenDatetime)


@pytest.fixture
def run_ticks():
    """Let the loop go round N times, then stop it.

    The loop sleeps on `asyncio.wait_for(stop.wait(), timeout=tick)`, whose
    floor is 30 seconds, so the sleep is what gets replaced rather than the
    clock: no test here waits on anything real. The loop checks `stop` at the
    top and waits on it at the bottom, so setting it after N sleeps ends the
    loop cleanly rather than cancelling it mid-pass.
    """

    def run(count: int = 1) -> None:
        stop = asyncio.Event()
        ticks = 0
        real_wait_for = asyncio.wait_for

        async def counted_wait_for(awaitable, timeout):
            nonlocal ticks
            ticks += 1
            if ticks >= count:
                stop.set()
            return await real_wait_for(awaitable, timeout=0.01)

        # Its own context, undone on exit. Never the test's own monkeypatch:
        # undoing that one here would also unwind the stubbed sweep and the
        # stubbed cursor, and the loop would start a real pass over the real
        # corpus on the next call.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(schedule.asyncio, "wait_for", counted_wait_for)
            asyncio.run(schedule.run_forever(stop))

    return run


class TestWhenItSweeps:
    def test_an_open_window_starts_one_pass(self, monkeypatch, cursor, passes, run_ticks):
        at(monkeypatch, SATURDAY)
        run_ticks(1)
        assert len(passes) == 1

    def test_a_weekday_starts_none(self, monkeypatch, cursor, passes, run_ticks):
        at(monkeypatch, TUESDAY)
        run_ticks(3)
        assert passes == []

    def test_many_ticks_in_one_window_still_sweep_once(
        self, monkeypatch, cursor, passes, run_ticks
    ):
        """Waking at 01:05 and again at 01:10 must not start a second pass on
        top of the first."""
        at(monkeypatch, SATURDAY)
        run_ticks(5)
        assert len(passes) == 1

    def test_the_pass_is_bounded_by_the_window_closing(
        self, monkeypatch, cursor, passes, run_ticks
    ):
        at(monkeypatch, SATURDAY)
        run_ticks(1)
        assert passes[0] == config.window_closes_at(SATURDAY)


class TestSurvivingARestart:
    """The reason the marker is in the cursor table rather than on the loop.

    The backend runs under `uvicorn --reload`, so saving a file restarts the
    process. With the date held in a local variable, every save during an open
    window started a whole fresh pass over the corpus.
    """

    def test_a_restart_does_not_sweep_again_the_same_day(
        self, monkeypatch, cursor, passes, run_ticks
    ):
        at(monkeypatch, SATURDAY)
        run_ticks(1)
        assert len(passes) == 1

        # A new process, with nothing in memory. Only the cursor remembers.
        run_ticks(1)
        assert len(passes) == 1

    def test_the_next_day_of_the_window_sweeps_again(
        self, monkeypatch, cursor, passes, run_ticks
    ):
        at(monkeypatch, datetime(2026, 9, 4, 12, 0))  # Friday
        run_ticks(1)

        at(monkeypatch, SATURDAY)
        run_ticks(1)

        assert len(passes) == 2

    def test_the_cursor_records_the_day_that_was_swept(
        self, monkeypatch, cursor, passes, run_ticks
    ):
        at(monkeypatch, SATURDAY)
        run_ticks(1)
        assert cursor[config.CURSOR_NAME] == 20260905


class TestFailure:
    def test_a_pass_that_raises_does_not_kill_the_scheduler(
        self, monkeypatch, cursor, run_ticks
    ):
        at(monkeypatch, SATURDAY)
        calls = 0

        def explode(collections=None, *, deadline=None, stop=None):
            nonlocal calls
            calls += 1
            raise RuntimeError("the sweep fell over")

        monkeypatch.setattr(sweep, "refresh_all", explode)

        run_ticks(2)

        assert calls >= 1  # it ran, and the loop kept going

    def test_a_pass_that_raises_is_retried_rather_than_written_off(
        self, monkeypatch, cursor, run_ticks
    ):
        """A sweep that died halfway should be tried again in this window, not
        abandoned until next weekend, so the cursor must not advance."""
        at(monkeypatch, SATURDAY)
        monkeypatch.setattr(
            sweep,
            "refresh_all",
            lambda collections=None, *, deadline=None, stop=None: (_ for _ in ()).throw(
                RuntimeError("boom")
            ),
        )

        run_ticks(1)

        assert config.CURSOR_NAME not in cursor

    def test_an_unreadable_cursor_skips_rather_than_sweeps(
        self, monkeypatch, passes, run_ticks
    ):
        """Fail safe. Re-running a pass because the database blinked rewrites
        the index for no reason; waiting one tick costs nothing."""
        at(monkeypatch, SATURDAY)
        monkeypatch.setattr(
            schedule.inventory,
            "read_cursor",
            lambda name, **k: (_ for _ in ()).throw(RuntimeError("db down")),
        )

        run_ticks(2)

        assert passes == []
