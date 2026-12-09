"""Every SQL statement authentication needs, and no policy at all.

Same shape as ingestion_pipeline/inventory.py, and the same connection
discipline: one short-lived `psycopg.connect` per operation rather than a shared
handle. On a single machine talking to a local Postgres this costs a couple of
milliseconds, and it buys the thing that matters more, which is that a dropped
connection is one failed request rather than a process that has to be restarted
before anyone can sign in again.

Decisions this module does not make: whether a password is correct, whether an
address is allowed, whether a session should be extended. It stores rows and
returns rows.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import psycopg
import psycopg.errors
import psycopg.rows

from auth.model import Session, User

log = logging.getLogger(__name__)

DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"


def dsn() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DSN)


@contextmanager
def _cursor() -> Iterator[psycopg.Cursor]:
    with psycopg.connect(dsn()) as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            yield cur


# Built rather than written twice, because `load_session` needs the same list
# qualified with a table alias and a hand-maintained second copy is how a column
# added to one query goes missing from the other.
_USER_FIELDS = (
    "id::text",
    "email",
    "email_domain",
    "full_name",
    "role",
    "status",
    "created_at",
    "last_login_at",
    "failed_logins",
    "locked_until",
)


def _user_columns(prefix: str = "") -> str:
    return ", ".join(f"{prefix}{field}" for field in _USER_FIELDS)


USER_COLUMNS = _user_columns()


def _user(row: dict[str, Any] | None, *, with_hash: bool = False) -> User | None:
    if row is None:
        return None
    return User(
        id=row["id"],
        email=row["email"],
        email_domain=row["email_domain"],
        full_name=row["full_name"],
        role=row["role"],
        status=row["status"],
        created_at=row["created_at"],
        last_login_at=row.get("last_login_at"),
        failed_logins=row.get("failed_logins", 0),
        locked_until=row.get("locked_until"),
        password_hash=row.get("password_hash") if with_hash else None,
    )


# ------------------------------------------------------------------- accounts


def count_users() -> int:
    with _cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM users")
        row = cur.fetchone()
        return int(row["n"]) if row else 0


def find_by_email(email: str) -> User | None:
    with _cursor() as cur:
        cur.execute(f"SELECT {USER_COLUMNS} FROM users WHERE email = %s", (email,))
        return _user(cur.fetchone())


def find_by_email_with_hash(email: str) -> User | None:
    """The login path's read. The only query that returns a password hash."""
    with _cursor() as cur:
        cur.execute(
            f"SELECT {USER_COLUMNS}, password_hash FROM users WHERE email = %s",
            (email,),
        )
        return _user(cur.fetchone(), with_hash=True)


def find_by_id(user_id: str) -> User | None:
    with _cursor() as cur:
        cur.execute(f"SELECT {USER_COLUMNS} FROM users WHERE id = %s", (user_id,))
        return _user(cur.fetchone())


class EmailAlreadyRegistered(Exception):
    """The unique index refused the insert. Raised, not returned, because the
    caller must decide what to tell the browser, and the honest answer is not
    always the true one."""


# Arbitrary but fixed. Any transaction that might create the bootstrap
# administrator takes this lock, so "am I the first account" is asked and
# answered by one caller at a time.
_BOOTSTRAP_LOCK_KEY = 8_274_119_004_551_233


def create_user(
    *,
    email: str,
    email_domain: str,
    full_name: str,
    password_hash: str,
    role: str,
    promote_if_first: bool = False,
) -> User:
    """Insert an account. Raises EmailAlreadyRegistered on a duplicate.

    The uniqueness check is the database's, not a prior SELECT. Two signups for
    the same address arriving together would both pass a SELECT and one would
    then fail here anyway, so the SELECT would only be a slower way to reach
    the same place.

    `promote_if_first` makes this account an administrator when no other exists.
    That decision is taken **here**, inside the same transaction as the insert
    and behind an advisory lock, because it cannot be taken anywhere else and
    still be correct.

    The bug this replaces: the caller used to count users, decide a role, hash a
    password, and then insert, across three separate connections. Concurrent
    signups all read zero and all became administrators. The window was not
    microseconds either, because Argon2 runs between the count and the insert,
    so eight simultaneous requests produced eight administrators every time.

    The lock is transaction-scoped, so it releases on commit or rollback with no
    cleanup path to forget. Signup is rare and rate limited, so serialising it
    costs nothing worth measuring.
    """
    try:
        with psycopg.connect(dsn()) as conn:
            with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
                if promote_if_first:
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(%s)", (_BOOTSTRAP_LOCK_KEY,)
                    )
                    # Read after the lock, never before. Whoever waited here
                    # sees the row the winner committed, because a new statement
                    # takes a new snapshot.
                    cur.execute("SELECT EXISTS (SELECT 1 FROM users) AS taken")
                    row = cur.fetchone()
                    if row is not None and not row["taken"]:
                        role = "admin"

                cur.execute(
                    f"""
                    INSERT INTO users (email, email_domain, full_name, password_hash, role)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING {USER_COLUMNS}
                    """,
                    (email, email_domain, full_name, password_hash, role),
                )
                created = _user(cur.fetchone())
                assert created is not None  # RETURNING on a successful INSERT
                return created
    except psycopg.errors.UniqueViolation as exc:
        raise EmailAlreadyRegistered(email) from exc


def set_password(user_id: str, password_hash: str) -> None:
    """Replace the hash and clear the lockout.

    Clearing `failed_logins` and `locked_until` is the point of doing both in
    one statement: someone who just proved control of the mailbox and set a new
    password should not then be told the account is locked.
    """
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE users
               SET password_hash = %s,
                   password_changed_at = now(),
                   failed_logins = 0,
                   locked_until = NULL
             WHERE id = %s
            """,
            (password_hash, user_id),
        )


def record_login_success(user_id: str) -> None:
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE users
               SET last_login_at = now(), failed_logins = 0, locked_until = NULL
             WHERE id = %s
            """,
            (user_id,),
        )


def record_login_failure(user_id: str, *, threshold: int, lock_minutes: int) -> None:
    """Count the failure and lock the account once it crosses the threshold.

    Done in one statement so two simultaneous wrong guesses cannot both read
    the same count and each write threshold-1.
    """
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE users
               SET failed_logins = CASE
                       -- A lock that has run out starts the count fresh, so an
                       -- expired lockout does not sit one failure away from
                       -- re-locking forever. The service only reaches here once
                       -- a still-valid lock has been let through, so a past
                       -- locked_until means the window has closed.
                       WHEN locked_until IS NOT NULL AND locked_until <= now()
                       THEN 1
                       ELSE failed_logins + 1
                   END,
                   locked_until = CASE
                       WHEN locked_until IS NOT NULL AND locked_until <= now()
                       THEN NULL
                       WHEN failed_logins + 1 >= %(threshold)s
                       THEN now() + make_interval(mins => %(lock_minutes)s)
                       ELSE locked_until
                   END
             WHERE id = %(user_id)s
            """,
            {
                "user_id": user_id,
                "threshold": threshold,
                "lock_minutes": lock_minutes,
            },
        )


# ------------------------------------------------------------------- sessions


def create_session(
    *,
    user_id: str,
    token_hash: str,
    csrf_hash: str,
    idle_minutes: int,
    absolute_hours: int,
    user_agent: str,
    ip: str,
) -> Session:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_sessions (
                user_id, token_hash, csrf_hash,
                expires_at, absolute_expires_at, user_agent, ip
            )
            VALUES (
                %(user_id)s, %(token_hash)s, %(csrf_hash)s,
                now() + make_interval(mins => %(idle_minutes)s),
                now() + make_interval(hours => %(absolute_hours)s),
                %(user_agent)s, %(ip)s
            )
            RETURNING id::text, user_id::text, issued_at, last_seen_at,
                      expires_at, absolute_expires_at, csrf_hash
            """,
            {
                "user_id": user_id,
                "token_hash": token_hash,
                "csrf_hash": csrf_hash,
                "idle_minutes": idle_minutes,
                "absolute_hours": absolute_hours,
                # Truncated rather than rejected: this is a diagnostic field and
                # a 4 KB user agent should not fail a login.
                "user_agent": user_agent[:400],
                "ip": ip[:64],
            },
        )
        row = cur.fetchone()
        assert row is not None
        return Session(
            id=row["id"],
            user_id=row["user_id"],
            issued_at=row["issued_at"],
            last_seen_at=row["last_seen_at"],
            expires_at=row["expires_at"],
            absolute_expires_at=row["absolute_expires_at"],
            csrf_hash=row["csrf_hash"],
        )


def load_session(token_hash: str) -> tuple[User, Session] | None:
    """Resolve a cookie to an account, or None.

    One query joining both tables, because this runs on every request. The
    expiry conditions are in the WHERE clause rather than checked in Python so
    that "expired" and "not found" are indistinguishable from the outside, and
    so the comparison uses the database's clock rather than this process's.
    """
    with _cursor() as cur:
        cur.execute(
            f"""
            SELECT s.id::text AS session_id, s.user_id::text AS session_user_id,
                   s.issued_at, s.last_seen_at, s.expires_at,
                   s.absolute_expires_at, s.csrf_hash,
                   {_user_columns("u.")}
              FROM user_sessions s
              JOIN users u ON u.id = s.user_id
             WHERE s.token_hash = %s
               AND s.revoked_at IS NULL
               AND s.expires_at > now()
               AND s.absolute_expires_at > now()
            """,
            (token_hash,),
        )
        row = cur.fetchone()
        if row is None:
            return None

        user = _user(row)
        assert user is not None
        session = Session(
            id=row["session_id"],
            user_id=row["session_user_id"],
            issued_at=row["issued_at"],
            last_seen_at=row["last_seen_at"],
            expires_at=row["expires_at"],
            absolute_expires_at=row["absolute_expires_at"],
            csrf_hash=row["csrf_hash"],
        )
        return user, session


def touch_session(session_id: str, *, idle_minutes: int) -> datetime | None:
    """Push the idle expiry forward. Returns the new expiry.

    Capped at the absolute expiry by `LEAST`, so a session that is used
    constantly still ends when it was always going to end.
    """
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE user_sessions
               SET last_seen_at = now(),
                   expires_at = LEAST(
                       now() + make_interval(mins => %(idle_minutes)s),
                       absolute_expires_at
                   )
             WHERE id = %(session_id)s
             RETURNING expires_at
            """,
            {"session_id": session_id, "idle_minutes": idle_minutes},
        )
        row = cur.fetchone()
        return row["expires_at"] if row else None


def revoke_session(session_id: str) -> None:
    with _cursor() as cur:
        cur.execute(
            "UPDATE user_sessions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
            (session_id,),
        )


def set_password_and_revoke(
    user_id: str, password_hash: str, *, except_session_id: str | None = None
) -> int:
    """Replace the hash and revoke sessions in one transaction.

    Both or neither. Done separately, a failure between them left the password
    changed while the old sessions stayed valid, which is the one thing a reset
    exists to prevent, and left no audit line because the event write came
    after the failing revoke. Returns the number of sessions revoked.

    Clears `failed_logins`/`locked_until` for the same reason `set_password`
    does: someone who just set a new password should not then be told the
    account is locked.
    """
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE users
               SET password_hash = %s,
                   password_changed_at = now(),
                   failed_logins = 0,
                   locked_until = NULL
             WHERE id = %s
            """,
            (password_hash, user_id),
        )
        cur.execute(
            """
            UPDATE user_sessions
               SET revoked_at = now()
             WHERE user_id = %(user_id)s
               AND revoked_at IS NULL
               AND (%(keep)s::uuid IS NULL OR id <> %(keep)s::uuid)
            """,
            {"user_id": user_id, "keep": except_session_id},
        )
        return cur.rowcount


def revoke_all_sessions(user_id: str, *, except_session_id: str | None = None) -> int:
    """Sign every browser out. Used after a password change.

    A password reset that leaves an attacker's existing session alive has
    changed a credential and nothing else.
    """
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE user_sessions
               SET revoked_at = now()
             WHERE user_id = %(user_id)s
               AND revoked_at IS NULL
               AND (%(keep)s::uuid IS NULL OR id <> %(keep)s::uuid)
            """,
            {"user_id": user_id, "keep": except_session_id},
        )
        return cur.rowcount


def trim_sessions(user_id: str, *, keep: int) -> int:
    """Revoke all but the `keep` most recent live sessions for an account."""
    with _cursor() as cur:
        cur.execute(
            """
            UPDATE user_sessions
               SET revoked_at = now()
             WHERE id IN (
                 SELECT id FROM user_sessions
                  WHERE user_id = %(user_id)s
                    AND revoked_at IS NULL
                    AND expires_at > now()
                  ORDER BY issued_at DESC
                  OFFSET %(keep)s
             )
            """,
            {"user_id": user_id, "keep": keep},
        )
        return cur.rowcount


def purge_expired_sessions(*, older_than_days: int = 0) -> int:
    """Delete rows nothing can use any more. Called on a schedule, not inline.

    All three ways a session dies, because `load_session` refuses on all three
    and none of them can be revived: the idle clock ran out, the absolute clock
    ran out, or it was revoked by a logout, a logout-everywhere, a password
    change or the per-account session cap. Leaving the idle-expired ones out,
    as this did, kept a row that stopped working days ago until its absolute
    clock caught up.

    Not inline on the request path on purpose. A lookup that finds nothing
    cannot tell an expired session from a cookie somebody invented, so deleting
    there would mean a write for every junk cookie an attacker sends.
    """
    with _cursor() as cur:
        cur.execute(
            """
            DELETE FROM user_sessions
             WHERE expires_at < now() - make_interval(days => %(grace)s)
                OR absolute_expires_at < now() - make_interval(days => %(grace)s)
                OR (revoked_at IS NOT NULL
                    AND revoked_at < now() - make_interval(days => %(grace)s))
            """,
            {"grace": older_than_days},
        )
        return cur.rowcount


# ------------------------------------------------------------- rate limiting


def bump_rate_limit(*, scope: str, subject: str, window_minutes: int) -> int:
    """Count one attempt and return the number now in the current window.

    A fixed window, in one statement. The CASE is what makes it a window rather
    than a running total: the first attempt after the window has passed resets
    the count to 1 instead of adding to it.
    """
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO auth_rate_limits (scope, subject, window_start, attempts)
            VALUES (%(scope)s, %(subject)s, now(), 1)
            ON CONFLICT (scope, subject) DO UPDATE
               SET window_start = CASE
                       WHEN auth_rate_limits.window_start
                            < now() - make_interval(mins => %(window)s)
                       THEN now() ELSE auth_rate_limits.window_start END,
                   attempts = CASE
                       WHEN auth_rate_limits.window_start
                            < now() - make_interval(mins => %(window)s)
                       THEN 1 ELSE auth_rate_limits.attempts + 1 END
             RETURNING attempts
            """,
            {"scope": scope, "subject": subject, "window": window_minutes},
        )
        row = cur.fetchone()
        return int(row["attempts"]) if row else 1


def clear_rate_limit(*, scope: str, subject: str) -> None:
    """Forget an attempt count, after the attempt it was guarding succeeded."""
    with _cursor() as cur:
        cur.execute(
            "DELETE FROM auth_rate_limits WHERE scope = %s AND subject = %s",
            (scope, subject),
        )


def purge_stale_rate_limits(*, older_than_hours: int = 24) -> int:
    with _cursor() as cur:
        cur.execute(
            """
            DELETE FROM auth_rate_limits
             WHERE window_start < now() - make_interval(hours => %s)
            """,
            (older_than_hours,),
        )
        return cur.rowcount


# -------------------------------------------------------------------- events


def record_event(
    *,
    event: str,
    user_id: str | None = None,
    email: str = "",
    ip: str = "",
    user_agent: str = "",
    detail: str = "",
) -> None:
    """Append to the audit trail. Never raises.

    An audit write must not be able to fail a login: the operator loses a line,
    the person keeps their afternoon. The failure is logged so it is not silent
    (fail safe, not fail silent).
    """
    try:
        with _cursor() as cur:
            cur.execute(
                """
                INSERT INTO auth_events (event, user_id, email, ip, user_agent, detail)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (event, user_id, email[:254], ip[:64], user_agent[:400], detail[:500]),
            )
    except Exception:
        log.warning("Could not record auth event %s", event, exc_info=True)


def now() -> datetime:
    """This process's clock, for the few places that need one.

    Everything that matters uses the database's `now()` instead, so a container
    with a drifting clock cannot extend its own sessions.
    """
    return datetime.now(timezone.utc)
