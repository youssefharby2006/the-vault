"""What a deployment decides about the refresh sweep.

Read once at import, like every other config module here.

The defaults are shaped by one fact: this runs on the same Mac mini that serves
answers. Re-embedding is the most expensive thing the machine does, and it
competes directly with the model a consultant is waiting on. So the sweep is
confined to the weekend, is capped per run, and pauses between documents.
"""

from __future__ import annotations

import os


def _optional_int(name: str, default: int | None) -> int | None:
    """A bound, or None for no bound.

    Empty or a value of zero or less means unlimited. Zero is not "do nothing"
    here: the pass stops on the window closing rather than on a count, so a
    number is a ceiling somebody chose and its absence is the normal case.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None
    return value if value > 0 else None


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be a number, got {raw!r}") from None


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return raw in {"1", "true", "yes", "on"} if raw else default


def _csv(name: str, default: str) -> tuple[str, ...]:
    return tuple(
        part.strip()
        for part in os.environ.get(name, default).split(",")
        if part.strip()
    )


# Off unless a deployment turns it on, for the same reason the ClickUp poller
# is: importing the API should not start a process that fetches the public web
# and rewrites the index.
ENABLED = _bool("REFRESH_ENABLED", False)

# Which collections to sweep. Every one of them keys document_chunks and
# ingested_documents the same way, so adding a source here is the whole change.
#
# external_evidence is included because otherwise nothing would ever re-check a
# page the deep-search fallback ingested, and it would sit at whatever it said
# on the day a question happened to surface it. Empty today, and that is not a
# reason to leave it out: the gap would only be noticed once the fallback had
# been running long enough for the pages to be stale.
#
# clickup_internal is deliberately absent, and would be excluded anyway by
# SELF_MAINTAINED_ORIGINS. Its connector re-checks every fifteen minutes.
COLLECTIONS = _csv("REFRESH_COLLECTIONS", "hubspot_docs,external_evidence")

# Monday is 0, Sunday is 6. Friday and Saturday, the company's weekend,
# because that is when the machine is free and a re-embed is not competing with
# a live question.
DAYS = frozenset(
    int(day) for day in _csv("REFRESH_DAYS", "4,5") if day.isdigit() and 0 <= int(day) <= 6
)

# The hours of those days it may run in, as [start, end). Local time on the
# machine, which is the clock whoever set the window was thinking in (TZ in
# docker-compose.yml). 0 to 24 is the whole day: with Friday and Saturday, one
# 48-hour window from 00:00 Friday to 23:59 Saturday.
START_HOUR = _int("REFRESH_START_HOUR", 0)
END_HOUR = _int("REFRESH_END_HOUR", 24)

# How often to wake and ask whether the window is open. Checking every few
# minutes is enough for something that runs on a weekend.
TICK_SECONDS = _int("REFRESH_TICK_SECONDS", 300)

# Where the scheduler records the day it last swept. In the cursor table rather
# than in a variable on the loop, for the reason clickup/sync.py gives for its
# own: the backend runs under `uvicorn --reload`, so the process restarts every
# time a file is saved, and an in-memory marker resets with it. Under reload
# that meant a fresh full pass on every save for as long as the window was
# open; on a plain restart it meant the same. The date is stored as YYYYMMDD
# because write_cursor is monotonic over integers, which is also what stops a
# clock that steps backwards from re-running a pass that already happened.
CURSOR_NAME = os.environ.get("REFRESH_CURSOR_NAME", "corpus_refresh")

# Unbounded by default: a pass updates everything that actually changed.
#
# It used to stop after 200 re-indexes, which meant a week where the source
# republished more than that left the remainder for the following weekend, and
# a sustained rate above the cap meant the corpus never caught up at all. The
# cap was also doing a second job it was never named for, which was stopping a
# long pass from running into Monday morning. That job now belongs to the
# window (see `window_closes_at`), which is a better bound for it: it stops the
# pass for the reason that actually matters, and nothing is lost when it does,
# because `candidates` orders by least-recently-checked and the next pass
# resumes where this one stopped.
#
# Set a positive integer to impose a ceiling anyway. Zero or empty means none.
MAX_REINDEX_PER_RUN = _optional_int("REFRESH_MAX_REINDEX_PER_RUN", None)

# Same, for how many documents a pass may look at. Unbounded, because "update
# everything that needs it" is not true if the pass stops looking first, and a
# check is one conditional request or, when the sitemap answers, none at all.
MAX_CHECKS_PER_RUN = _optional_int("REFRESH_MAX_CHECKS_PER_RUN", None)

# Politeness toward the source, and headroom for the machine. A document check
# is cheap; doing three thousand of them back to back is not neighbourly.
DELAY_BETWEEN_DOCUMENTS = _float("REFRESH_DELAY_SECONDS", 0.5)

REQUEST_TIMEOUT_SECONDS = _float("REFRESH_REQUEST_TIMEOUT_SECONDS", 30)

# Hosts that serve the markdown source of a page when the URL is asked for with
# a .md suffix, which is the llms.txt convention.
#
# This is not an optimisation, it is a correctness requirement. The 313
# developers.hubspot.com documents in the corpus were indexed from their .md
# form and cleaned with preprocess_hubspot_md; the 1,784 knowledge.hubspot.com
# ones were extracted from HTML and cleaned with preprocess_markdown.
# knowledge.hubspot.com answers 404 for .md. Refreshing either through the
# other's path would rewrite it into a different shape than it was indexed in,
# and the whole corpus would drift apart one weekend at a time.
# Use the source's sitemap to decide what to look at. One request describes when
# every page changed, and turns most of a sweep into no requests at all. It also
# finds articles published since the corpus was built, which is the only way the
# Vault ever learns about one.
USE_SITEMAP = _bool("REFRESH_USE_SITEMAP", True)

# Origins that keep themselves current and must be left alone.
#
# ClickUp is the case this exists for. Its documents come from the API with a
# token, and clickup/sync.py already compares content hashes every fifteen
# minutes and swaps changed tasks atomically, which is both more timely and
# more correct than anything this sweep could do. Their source_path is the web
# UI URL, app.clickup.com/t/..., which answers an unauthenticated request with
# 200 and a 131 KB app shell containing no article. The sweep would extract
# nothing from all thirty of them, every weekend, and log thirty failures.
#
# Not a deletion risk: an extraction failure is an outage outcome and never
# advances the missing counter. It is noise, and noise in the one log an
# operator has to trust.
#
# Notion is the same case: notion/sync.py polls the API and compares hashes,
# and a page's source_path is a notion.so address that answers an
# unauthenticated request with the app shell.
SELF_MAINTAINED_ORIGINS = frozenset(
    _csv("REFRESH_SELF_MAINTAINED_ORIGINS", "clickup,notion")
)

MARKDOWN_HOSTS = frozenset(
    _csv("REFRESH_MARKDOWN_HOSTS", "developers.hubspot.com")
)

# ------------------------------------------------------------ deletion policy

# A document must be confirmed missing this many consecutive times, across at
# least this many hours, before it is soft-deleted (FR-25). Both conditions,
# not either: three checks inside one Saturday is not evidence that a page is
# gone, it is evidence that one afternoon went badly.
MISSING_RUNS_BEFORE_DELETE = _int("REFRESH_MISSING_RUNS_BEFORE_DELETE", 3)
MISSING_HOURS_BEFORE_DELETE = _int("REFRESH_MISSING_HOURS_BEFORE_DELETE", 72)

# If a single pass would remove more than this share of a collection, it removes
# nothing and says so loudly. A source that returns 404 for everything after a
# bad deploy must not be able to empty the corpus.
MAX_DELETE_FRACTION = _float("REFRESH_MAX_DELETE_FRACTION", 0.05)

# ------------------------------------------------------------------- priming

# What to do with a document that has no recorded content hash, which is every
# document loaded before this pipeline existed.
#
# False, the default, records what is on the server now and does not re-index:
# the chunks in the database came from that page, so they are presumed current,
# and priming 2,000 documents costs 2,000 fetches instead of 2,000 re-embeds.
# The cost is that a page which changed before the first sweep is not noticed
# until it changes again.
#
# True re-indexes every unprimed document, which is correct and expensive. Worth
# running once, deliberately, out of hours.
REINDEX_UNPRIMED = _bool("REFRESH_REINDEX_UNPRIMED", False)


def window_is_open(moment) -> bool:
    """Whether the sweep may run at `moment` (a datetime).

    Taken as an argument rather than read from the clock so the schedule can be
    tested without waiting for Saturday.
    """
    return moment.weekday() in DAYS and START_HOUR <= moment.hour < END_HOUR


def window_closes_at(moment):
    """When the open window containing `moment` ends, or None if it is shut.

    The pass checks this between documents. Re-embedding competes with the
    model serving answers, and the window is the whole reason the sweep waits
    for the weekend, so running past it would give away the thing the schedule
    was protecting.
    """
    if not window_is_open(moment):
        return None

    from datetime import timedelta

    # Midnight plus END_HOUR, not replace(hour=END_HOUR): 24 is a valid end,
    # the whole day, and replace() refuses it.
    midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    end = midnight + timedelta(hours=END_HOUR)

    # A window that runs to midnight carries into the next day when that day's
    # window opens at midnight: Friday 00:00 to Saturday 24:00 is one window,
    # so a pass started on Friday runs on into Saturday rather than stopping at
    # Friday midnight. Bounded by the seven days of a week.
    for _ in range(7):
        if not (END_HOUR >= 24 and START_HOUR == 0 and end.weekday() in DAYS):
            break
        end += timedelta(hours=END_HOUR)
    return end


def describe_window() -> str:
    """The configured window, for a log line somebody has to read at a glance."""
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    days = ", ".join(names[day] for day in sorted(DAYS)) or "no days"
    return f"{days} between {START_HOUR:02d}:00 and {END_HOUR:02d}:00"
