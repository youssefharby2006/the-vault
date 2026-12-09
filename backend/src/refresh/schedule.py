"""Run the weekend maintenance: the corpus sweep, then the auth tidy-up.

The constraint this exists for: re-embedding is the most expensive thing this
machine does, and it runs on the same Mac mini that serves answers. A sweep that
started on a Tuesday afternoon would be taking the model away from a consultant
on a client call, which is the one trade this product is never allowed to make.

So the loop is deliberately dumb. It wakes every few minutes, asks whether the
window is open, and sleeps again if it is not. No cron, no persisted schedule,
nothing to get out of step with the process that is actually running. A restart
mid-weekend resumes, because `candidates` orders by least-recently-checked and
whatever was already done sorts to the back.

One pass per open window, not one per tick: the date it last swept is
remembered so that waking at 01:05 and again at 01:10 does not start a second
sweep on top of the first. That date lives in the cursor table, not on the
loop, because this process runs under `uvicorn --reload` and restarts whenever
a file is saved. An in-memory marker resets with the process, so a save at
11:00 on a Saturday started a whole fresh pass, and so did every save after it.
clickup/sync.py moved its cleanup off an in-memory counter for the same reason;
the two sweeps share a window and now remember their last run the same way.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime

from auth import cleanup as auth_cleanup
from ingestion_pipeline import inventory
from refresh import config, sweep

log = logging.getLogger(__name__)


def _already_swept_today(now: datetime) -> bool:
    """Whether a pass has already run in this calendar day's window.

    A cursor that cannot be read is treated as "already swept": the sweep
    rewrites the index, and doing that twice because the database was briefly
    unreachable is worse than waiting for the next tick to ask again.
    """
    try:
        return inventory.read_cursor(config.CURSOR_NAME) >= int(now.strftime("%Y%m%d"))
    except Exception:
        log.exception("could not read the refresh cursor, skipping this tick")
        return True


def _record_swept(now: datetime) -> None:
    """Written only after a pass finished, so one that died halfway is retried
    on the next tick rather than written off until next weekend."""
    try:
        inventory.write_cursor(config.CURSOR_NAME, int(now.strftime("%Y%m%d")))
    except Exception:
        log.exception("could not record that the refresh ran")


async def _mirror(stop: asyncio.Event, halt: threading.Event) -> None:
    await stop.wait()
    halt.set()


async def run_forever(stop: asyncio.Event | None = None) -> None:
    """Sweep once per open window until asked to stop.

    The pass itself is blocking, so it runs on a worker thread rather than on
    the event loop serving requests. A failed pass is logged and the loop
    continues: a refresh that stops on the first outage needs somebody to
    notice, and this one comes back next weekend on its own.
    """
    stop = stop or asyncio.Event()
    tick = max(30, config.TICK_SECONDS)

    ceiling = (
        f"at most {config.MAX_REINDEX_PER_RUN} re-index(es) per pass"
        if config.MAX_REINDEX_PER_RUN is not None
        else "re-indexing everything that changed, until the window closes"
    )
    log.info(
        "refresh scheduler started: %s, collections %s, %s",
        config.describe_window(),
        ", ".join(config.COLLECTIONS),
        ceiling,
    )

    # The pass runs on a worker thread, which neither a cancel nor the
    # asyncio stop can reach. It checks this between documents instead, so a
    # reload stops it in seconds rather than waiting out the shutdown grace
    # period and abandoning a thread that is still writing.
    halt = threading.Event()
    mirror = asyncio.create_task(_mirror(stop, halt))
    try:
        await _loop(stop, halt, tick)
    finally:
        mirror.cancel()


async def _loop(stop: asyncio.Event, halt: threading.Event, tick: int) -> None:
    while not stop.is_set():
        now = datetime.now()

        if config.window_is_open(now) and not _already_swept_today(now):
            try:
                # Bounded by the window rather than by a document count. The
                # pass rebuilds everything that changed, and stops when the
                # window it was waiting for closes.
                deadline = config.window_closes_at(now)
                reports = await asyncio.to_thread(
                    sweep.refresh_all, None, deadline=deadline, stop=halt
                )
                for report in reports:
                    log.info("refresh pass: %s", report.summary())
                    if report.errors:
                        log.warning(
                            "refresh had %d error(s) in %s; first: %s",
                            len(report.errors),
                            report.collection,
                            report.errors[0],
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("refresh pass raised, continuing")
            else:
                if halt.is_set():
                    # Stopped for shutdown, not finished. Today stays open, so
                    # the next process resumes the pass, least-recently-checked
                    # first, instead of a Saturday reload ending Saturday.
                    log.info("refresh pass stopped for shutdown; resumes on next start")
                else:
                    _record_swept(now)

            if stop.is_set():
                break

            # Runs whether or not the sweep went well, because deleting dead
            # sessions has nothing to do with the corpus, and a pass that fell
            # over is exactly when nobody wants a second thing to have quietly
            # not run. On a worker thread like the sweep: psycopg is
            # synchronous, and a blocking call here stalls every answer
            # streaming out of /api/ask at that moment.
            try:
                await asyncio.to_thread(auth_cleanup.purge)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("auth cleanup raised, continuing")

        try:
            await asyncio.wait_for(stop.wait(), timeout=tick)
        except asyncio.TimeoutError:
            continue
