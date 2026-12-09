"""The weekend tidy-up: dead sessions and stale counters go, the audit stays.

Neither table was ever pruned. Nothing called the purge helpers, so a row was
written on every sign-in and every rate-limited attempt and none were ever
removed. Not urgent at this scale, which is why it rides the weekend window
rather than a loop of its own.
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.user_sessions')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(), reason="no PostgreSQL with auth.sql at TEST_DATABASE_URL"
)


@pytest.fixture(autouse=True)
def dsn(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)


@pytest.fixture
def person():
    """An account with nothing else in the database depending on it."""
    email = f"purge-{uuid.uuid4().hex[:12]}@example-test.com"
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (email, email_domain, full_name, password_hash,
                               role, status)
            VALUES (%s, 'example-test.com', 'Purge Person', 'x', 'employee',
                    'active')
            RETURNING id::text
            """,
            (email,),
        )
        user_id = cur.fetchone()[0]
        conn.commit()
    yield user_id
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()


def add_session(user_id: str, *, expires: str, absolute: str, revoked: str | None = None):
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO user_sessions (user_id, token_hash, csrf_hash,
                                       expires_at, absolute_expires_at,
                                       revoked_at)
            VALUES (%s, %s, %s, now() + interval '{expires}',
                    now() + interval '{absolute}',
                    {'NULL' if revoked is None else f"now() + interval '{revoked}'"})
            RETURNING id::text
            """,
            (user_id, uuid.uuid4().hex, uuid.uuid4().hex),
        )
        session_id = cur.fetchone()[0]
        conn.commit()
        return session_id


def alive(session_id: str) -> bool:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM user_sessions WHERE id = %s", (session_id,))
        return cur.fetchone() is not None


class TestSessions:
    def test_a_live_session_is_left_alone(self, person):
        from auth import cleanup

        session = add_session(person, expires="1 hour", absolute="7 days")
        cleanup.purge()
        assert alive(session)

    def test_an_idle_expired_session_goes(self, person):
        """The case the query used to miss. `load_session` refuses on
        expires_at, so this row stopped working when the idle clock ran out,
        but the purge only looked at the absolute one and kept it for days."""
        from auth import cleanup

        session = add_session(person, expires="-1 hour", absolute="7 days")
        cleanup.purge()
        assert not alive(session)

    def test_a_session_past_its_absolute_clock_goes(self, person):
        from auth import cleanup

        session = add_session(person, expires="1 hour", absolute="-1 hour")
        cleanup.purge()
        assert not alive(session)

    def test_a_revoked_session_goes(self, person):
        """Logout, logout-everywhere, a password change and the per-user cap
        all revoke rather than delete, so this is most of what accumulates."""
        from auth import cleanup

        session = add_session(
            person, expires="1 hour", absolute="7 days", revoked="-1 minute"
        )
        cleanup.purge()
        assert not alive(session)

    def test_the_grace_period_holds_a_row_back(self, person, monkeypatch):
        from auth import cleanup

        monkeypatch.setattr(cleanup, "SESSION_GRACE_DAYS", 30)
        session = add_session(person, expires="-1 hour", absolute="-1 hour")
        cleanup.purge()
        assert alive(session)


class TestRateLimits:
    def _counter(self, subject: str, *, age: str) -> None:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO auth_rate_limits (scope, subject, window_start, attempts)
                VALUES ('login:email', %s, now() - interval '{age}', 3)
                """,
                (subject,),
            )
            conn.commit()

    def _exists(self, subject: str) -> bool:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM auth_rate_limits WHERE subject = %s", (subject,)
            )
            return cur.fetchone() is not None

    def test_a_counter_still_inside_its_window_survives(self):
        from auth import cleanup

        subject = f"fresh-{uuid.uuid4().hex[:8]}"
        self._counter(subject, age="5 minutes")
        try:
            cleanup.purge()
            assert self._exists(subject), "a live limiter was deleted"
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM auth_rate_limits WHERE subject = %s", (subject,)
                )
                conn.commit()

    def test_a_counter_long_past_its_window_goes(self):
        from auth import cleanup

        subject = f"stale-{uuid.uuid4().hex[:8]}"
        self._counter(subject, age="3 days")
        cleanup.purge()
        assert not self._exists(subject)


class TestTheAuditTrailIsNotTouched:
    def test_auth_events_survive(self, person):
        """Deliberately never purged. It is the only record of who signed in
        and from where, which is what somebody wants during an incident."""
        from auth import cleanup, store

        email = f"audit-{uuid.uuid4().hex[:10]}@example-test.com"
        store.record_event(event="login", email=email, ip="10.0.0.1")
        try:
            cleanup.purge()
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM auth_events WHERE email = %s", (email,))
                assert cur.fetchone()[0] == 1
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM auth_events WHERE email = %s", (email,))
                conn.commit()


class TestItNeverRaises:
    def test_a_broken_database_is_logged_not_thrown(self, monkeypatch):
        """It runs beside the corpus sweep on the weekend loop. Raising here
        would take out maintenance that has nothing to do with it."""
        from auth import cleanup

        def broken(**kwargs):
            raise RuntimeError("database is down")

        monkeypatch.setattr(cleanup.store, "purge_expired_sessions", broken)
        monkeypatch.setattr(cleanup.store, "purge_stale_rate_limits", broken)

        assert cleanup.purge() == (0, 0)
