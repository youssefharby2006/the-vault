"""Only one account can win the first-administrator bootstrap.

This is a regression test for a real bug, and it is written with real threads
because nothing else would have caught it. The original code counted users,
decided a role, hashed a password and then inserted, across three separate
connections. Every concurrent signup read zero and every one became an
administrator: eight simultaneous requests produced eight administrators,
because Argon2 runs between the count and the insert and holds the window open
for the better part of a tenth of a second.

Nothing is gated on the role yet, so the damage is not a live privilege
escalation. It is that the users table would quietly contain the wrong data on
the day FLAGS.rbac is switched on, which is a one-line change somebody makes
much later.
"""

from __future__ import annotations

import os
import threading
import uuid

import psycopg
import pytest

DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://vault:vault_secret@localhost:5432/vault_db"
)


def database_is_up() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.users')")
            return cur.fetchone()[0] is not None
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not database_is_up(),
    reason="no PostgreSQL with auth.sql applied at TEST_DATABASE_URL",
)

DOMAIN = "race-test.com"
CONCURRENT = 8


@pytest.fixture
def empty_users():
    """An empty users table, which is the only state this bug lives in.

    Deletes by domain rather than truncating, so a developer running this
    against a database with real accounts in it does not lose them. The test
    is skipped rather than run if anything else is present.
    """
    def clear():
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE email_domain = %s", (DOMAIN,))
            conn.commit()

    clear()

    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM users")
        if cur.fetchone()[0] != 0:
            pytest.skip("users table is not empty; the bootstrap path cannot be tested")

    yield
    clear()


@pytest.fixture
def service(monkeypatch):
    from auth import config, service as auth_service
    from auth.passwords import Argon2Hasher

    monkeypatch.setenv("DATABASE_URL", DSN)
    monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({DOMAIN}))
    monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", True)

    return auth_service.AuthService(
        hasher=Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1),
    )


def roles_created() -> dict[str, int]:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT role, count(*) FROM users WHERE email_domain = %s GROUP BY role",
            (DOMAIN,),
        )
        return dict(cur.fetchall())


class TestBootstrapRace:
    def test_simultaneous_signups_produce_exactly_one_administrator(
        self, service, empty_users
    ):
        """The regression. Threads are released together by a barrier, so they
        are inside sign_up at the same moment rather than merely started at
        the same moment."""
        from auth.service import RequestContext

        barrier = threading.Barrier(CONCURRENT)
        failures: list[str] = []

        def racer(index: int) -> None:
            try:
                barrier.wait(timeout=30)
                service.sign_up(
                    email=f"racer{index}-{uuid.uuid4().hex[:6]}@{DOMAIN}",
                    password="CorrectHorse42x",
                    full_name=f"Racer {index}",
                    context=RequestContext(ip="", user_agent="test"),
                )
            except Exception as exc:  # noqa: BLE001 - reported, not swallowed
                failures.append(f"{type(exc).__name__}: {exc}")

        threads = [
            threading.Thread(target=racer, args=(index,))
            for index in range(CONCURRENT)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        assert not failures, f"signups raised: {failures[:3]}"

        counts = roles_created()
        assert counts.get("admin", 0) == 1, (
            f"expected exactly one administrator, got {counts.get('admin', 0)}. "
            "The role decision has escaped the insert's transaction again."
        )
        assert counts.get("employee", 0) == CONCURRENT - 1

    def test_a_later_signup_is_never_promoted(self, service, empty_users):
        """Once an account exists the bootstrap is spent, whatever the config
        still says."""
        from auth.service import RequestContext

        context = RequestContext(ip="", user_agent="test")
        for index in range(3):
            service.sign_up(
                email=f"sequential{index}-{uuid.uuid4().hex[:6]}@{DOMAIN}",
                password="CorrectHorse42x",
                full_name=f"Person {index}",
                context=context,
            )

        counts = roles_created()
        assert counts.get("admin", 0) == 1
        assert counts.get("employee", 0) == 2

    def test_the_bootstrap_can_be_switched_off(self, service, empty_users, monkeypatch):
        """With it off, nobody is promoted and the deployment gets its
        administrator by an explicit UPDATE instead."""
        from auth import config
        from auth.service import RequestContext

        monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", False)

        service.sign_up(
            email=f"nobody-{uuid.uuid4().hex[:6]}@{DOMAIN}",
            password="CorrectHorse42x",
            full_name="Nobody Special",
            context=RequestContext(ip="", user_agent="test"),
        )

        counts = roles_created()
        assert counts.get("admin", 0) == 0
        assert counts.get("employee", 0) == 1
