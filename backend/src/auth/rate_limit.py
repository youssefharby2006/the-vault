"""How often one address, or one account, may try something.

Two limits on every sensitive endpoint, never one:

    per email    stops an attacker with a botnet grinding one account
    per client   stops an attacker with one machine grinding every account

Either alone is trivially evaded by moving along the other axis.

The counters live in Postgres (see auth.sql for why). This module owns the
policy: which scopes exist, what the ceilings are, and what happens at the
ceiling.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from auth import config, store

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limit:
    """One ceiling. `scope` namespaces the counter, so two limits on the same
    subject do not share a row."""

    scope: str
    maximum: int
    window_minutes: int


class RateLimited(Exception):
    """The ceiling was reached. Carries how long to wait, for Retry-After."""

    def __init__(self, limit: Limit) -> None:
        super().__init__(f"Too many attempts for {limit.scope}")
        self.limit = limit
        self.retry_after_seconds = limit.window_minutes * 60


def check(limit: Limit, subject: str) -> None:
    """Count one attempt against `limit`. Raises RateLimited at the ceiling.

    Counting first and refusing second is deliberate: an attempt that is refused
    still counts, so hammering a locked endpoint keeps it locked rather than
    resetting anything.

    `subject` is lower-cased and truncated so that an address differing only by
    case shares a counter, and a caller cannot grow the table with a long value.
    """
    if not subject:
        # No subject means no counter to keep. This happens when a client
        # address cannot be determined, and it is not a reason to refuse the
        # request: the other limit on the same endpoint still applies.
        return

    attempts = store.bump_rate_limit(
        scope=limit.scope,
        subject=subject.strip().lower()[:254],
        window_minutes=limit.window_minutes,
    )

    if attempts > limit.maximum:
        log.warning(
            "Rate limit %s reached for %s (%d attempts in %d minutes)",
            limit.scope,
            _redact(subject),
            attempts,
            limit.window_minutes,
        )
        raise RateLimited(limit)


def clear(limit: Limit, subject: str) -> None:
    """Forget the count, after the attempt it was guarding succeeded.

    Only ever called on success. A failed attempt that cleared its own counter
    would be a rate limiter that does nothing.
    """
    if subject:
        store.clear_rate_limit(scope=limit.scope, subject=subject.strip().lower()[:254])


def _redact(subject: str) -> str:
    """Enough of an address to correlate two log lines, not enough to be a list.

    The audit table holds the full address for the operator who needs it. The
    log line does not need to.
    """
    local, sep, domain = subject.partition("@")
    if not sep:
        return subject[:3] + "..."
    return f"{local[:2]}...@{domain}"


# The ceilings. Every one of these is configurable, because the right number
# depends on how many consultants share an office NAT.

LOGIN_PER_EMAIL = Limit(
    scope="login:email",
    maximum=config.LOGIN_MAX_PER_EMAIL,
    window_minutes=config.LOGIN_WINDOW_MINUTES,
)

LOGIN_PER_IP = Limit(
    scope="login:ip",
    maximum=config.LOGIN_MAX_PER_IP,
    window_minutes=config.LOGIN_WINDOW_MINUTES,
)

SIGNUP_PER_IP = Limit(
    scope="signup:ip",
    maximum=config.SIGNUP_MAX_PER_IP,
    window_minutes=config.SIGNUP_WINDOW_MINUTES,
)

# The same two axes on /change-password, which verifies the current password
# and so is a guessing oracle for anyone holding a session cookie.
PASSWORD_CHANGE_PER_ACCOUNT = Limit(
    scope="password_change:email",
    maximum=config.PASSWORD_CHANGE_MAX_PER_ACCOUNT,
    window_minutes=config.PASSWORD_CHANGE_WINDOW_MINUTES,
)

PASSWORD_CHANGE_PER_IP = Limit(
    scope="password_change:ip",
    maximum=config.PASSWORD_CHANGE_MAX_PER_IP,
    window_minutes=config.PASSWORD_CHANGE_WINDOW_MINUTES,
)

