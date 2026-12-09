"""Delete the auth rows nothing can use any more.

Two tables only ever grew. `user_sessions` keeps a row per sign-in and marks it
dead rather than removing it; `auth_rate_limits` keeps a counter per window and
the windows are minutes long. Neither is a problem at this scale, and that is
the honest reason this is a weekend job rather than a background loop of its
own: a dead credential nobody can use is untidy, not urgent.

`auth_events` is deliberately not touched. It is the only record of who signed
in, when, and from where, which is exactly what somebody would want during an
incident, and an audit trail that deletes itself is not one.

On the same weekend window as the corpus refresh and the ClickUp cleanup, so
maintenance happens when the machine is not answering questions.
"""

from __future__ import annotations

import logging
import os

from auth import store

log = logging.getLogger(__name__)


def _int(name: str, fallback: int) -> int:
    try:
        return int(os.environ.get(name, "") or fallback)
    except ValueError:
        return fallback


# Zero: a session that has expired or been revoked is gone on the next pass.
# It cannot be revived, and auth_events already records that it existed. Raise
# it to keep a grace period for reading recent sign-outs straight from the table.
SESSION_GRACE_DAYS = _int("AUTH_SESSION_PURGE_GRACE_DAYS", 0)

# Comfortably past the longest window any limiter uses, so a counter is only
# ever removed once it can no longer refuse anybody.
RATE_LIMIT_GRACE_HOURS = _int("AUTH_RATE_LIMIT_PURGE_GRACE_HOURS", 24)


def purge() -> tuple[int, int]:
    """Remove dead sessions and stale counters. Returns how many of each.

    Never raises: this is housekeeping running alongside the corpus sweep, and
    a failure here must not stop that or bring down the loop it runs on.
    """
    sessions = limits = 0

    try:
        sessions = store.purge_expired_sessions(older_than_days=SESSION_GRACE_DAYS)
    except Exception:
        log.exception("could not purge expired sessions")

    try:
        limits = store.purge_stale_rate_limits(older_than_hours=RATE_LIMIT_GRACE_HOURS)
    except Exception:
        log.exception("could not purge stale rate limits")

    if sessions or limits:
        log.info(
            "auth cleanup: removed %d dead session(s) and %d stale rate-limit "
            "counter(s)",
            sessions,
            limits,
        )
    return sessions, limits
