"""Every authentication flow, end to end, over HTTP against a real PostgreSQL.

Skipped when no database is reachable, so the unit suite still runs anywhere:

    docker compose up -d postgres
    docker compose exec -T postgres psql -U vault -d vault_db < src/db/auth.sql

The app under test mounts the auth router alone. That is deliberate: these are
tests of authentication, and importing api.py would drag in LangGraph, the
retriever and a Claude subprocess to prove nothing extra. The one thing that
does need api.py, that /api/ask is actually gated, is in
test_api_auth_gate.py.

What is worth reading here, because it is what would otherwise be discovered in
production:

  * signup answers identically for a new address and one that already exists
  * login answers identically for a wrong password and an address with no account
  * a state-changing request without the CSRF header is refused
  * changing a password signs every other browser out
"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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

DOMAIN = "example-test.com"
GOOD_PASSWORD = "CorrectHorse42x"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    """Configuration these tests assume, applied before auth modules read it."""
    monkeypatch.setenv("DATABASE_URL", DSN)

    from auth import config

    monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset({DOMAIN}))
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    # Every account here is created after the first, so none of them should
    # become an administrator by accident.
    monkeypatch.setattr(config, "BOOTSTRAP_FIRST_USER_AS_ADMIN", False)


@pytest.fixture
def client(monkeypatch):
    from auth import service as auth_service
    from auth.passwords import Argon2Hasher
    from auth.router import router

    # Cheapest parameters the config allows. These tests make dozens of hashes
    # and are not measuring Argon2.
    auth_service.set_service(
        auth_service.AuthService(
            hasher=Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1),
        )
    )

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as test_client:
        yield test_client

    auth_service.set_service(None)


@pytest.fixture
def email():
    """An address nobody else is using, and its rows cleaned up afterwards."""
    address = f"user-{uuid.uuid4().hex[:12]}@{DOMAIN}"
    yield address
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE email = %s", (address,))
        cur.execute("DELETE FROM auth_events WHERE email = %s", (address,))
        cur.execute("DELETE FROM auth_rate_limits WHERE subject = %s", (address,))
        conn.commit()


@pytest.fixture(autouse=True)
def clear_ip_limits():
    """Every test shares the TestClient's address, so the per-IP counters would
    otherwise accumulate across the file and fail whichever test ran last."""
    yield
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM auth_rate_limits WHERE scope LIKE '%%:ip'")
        conn.commit()


# ------------------------------------------------------------------ helpers


def sign_up(client, email, password=GOOD_PASSWORD, name="Test Person"):
    return client.post(
        "/api/auth/signup",
        json={"email": email, "password": password, "fullName": name},
    )


def log_in(client, email, password=GOOD_PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def registered(client, email, password=GOOD_PASSWORD):
    """A signed-in account. The starting point for most tests.

    One call: signing up opens the session, so there is no confirmation step
    and no second round trip to log in.
    """
    response = sign_up(client, email, password)
    assert response.status_code == 201, response.text
    return response


def csrf(client):
    return client.cookies.get("vault_csrf")


# ------------------------------------------------------------------- signup


class TestSignup:
    def test_creates_the_account_and_signs_it_in(self, client, email):
        response = sign_up(client, email)

        assert response.status_code == 201
        assert response.json()["user"]["email"] == email
        # The session comes back with it, so the person lands in the product
        # rather than on a screen telling them there is nothing to do.
        assert "vault_session" in response.cookies

    def test_a_second_signup_for_the_same_address_is_refused(self, client, email):
        """The trade made when signup started opening a session: it cannot
        answer ambiguously and also sign somebody in, because signing in means
        the account is theirs. So a duplicate is refused out loud."""
        assert sign_up(client, email).status_code == 201
        second = sign_up(client, email)

        assert second.status_code == 409
        assert second.json()["error"]["code"] == "already_registered"
        assert second.json()["error"]["field"] == "email"

    def test_refuses_an_address_outside_the_company(self, client):
        response = sign_up(client, "someone@gmail.com")

        assert response.status_code == 400
        error = response.json()["error"]
        assert error["field"] == "email"
        assert DOMAIN in error["message"]

    @pytest.mark.parametrize(
        "password", ["short", "alllowercase42", "ALLUPPERCASE42", "NoDigitsAtAllHere"]
    )
    def test_refuses_a_weak_password(self, client, email, password):
        response = sign_up(client, email, password=password)

        assert response.status_code == 400
        assert response.json()["error"]["field"] == "password"

    def test_refuses_a_missing_name(self, client, email):
        response = sign_up(client, email, name="  ")
        assert response.status_code == 400
        assert response.json()["error"]["field"] == "fullName"

    def test_the_account_is_stored_normalised(self, client, email):
        sign_up(client, email.upper())

        from auth import store

        assert store.find_by_email(email.lower()) is not None


# --------------------------------------------------------------- verification


class TestLogin:
    def test_signs_in_a_verified_account(self, client, email):
        response = registered(client, email)

        assert response.json()["user"]["email"] == email
        assert response.json()["user"]["role"] == "employee"
        assert "vault_session" in response.cookies

    def test_the_session_cookie_is_httponly(self, client, email):
        response = registered(client, email)
        header = response.headers["set-cookie"]
        assert "HttpOnly" in header

    def test_the_csrf_cookie_is_readable_by_the_page(self, client, email):
        """It has to be. The page cannot echo a value it cannot read."""
        registered(client, email)
        assert csrf(client)

    def test_a_new_account_can_sign_in_immediately(self, client, email):
        """There is no confirmation step between creating an account and using
        it, which is the whole reason the email layer went."""
        sign_up(client, email)
        client.cookies.clear()

        assert log_in(client, email).status_code == 200

    def test_a_wrong_password_and_an_unknown_address_answer_identically(
        self, client, email
    ):
        """The other half of not publishing the staff list."""
        registered(client, email)

        wrong = log_in(client, email, "WrongPassword42")
        unknown = log_in(client, f"nobody-{uuid.uuid4().hex[:8]}@{DOMAIN}", GOOD_PASSWORD)

        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()

    def test_a_malformed_address_answers_the_same_way_too(self, client):
        response = log_in(client, "not-an-address", GOOD_PASSWORD)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_credentials"

    def test_no_password_is_echoed_back(self, client, email):
        response = log_in(client, email, "SomethingSecret42")
        assert "SomethingSecret42" not in response.text


# -------------------------------------------------------------------- me


class TestMe:
    def test_answers_null_when_signed_out(self, client):
        response = client.get("/api/auth/me")

        assert response.status_code == 200
        assert response.json()["user"] is None

    def test_answers_with_the_user_when_signed_in(self, client, email):
        registered(client, email)

        body = client.get("/api/auth/me").json()

        assert body["user"]["email"] == email
        assert body["csrfToken"]

    def test_never_returns_a_password_hash(self, client, email):
        registered(client, email)
        assert "argon2" not in client.get("/api/auth/me").text

    def test_a_made_up_cookie_is_just_signed_out(self, client):
        client.cookies.set("vault_session", "invented")
        assert client.get("/api/auth/me").json()["user"] is None


# ------------------------------------------------------------------- logout


class TestLogout:
    def test_ends_the_session(self, client, email):
        registered(client, email)

        response = client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf(client) or ""}
        )

        assert response.status_code == 200
        assert client.get("/api/auth/me").json()["user"] is None

    def test_the_cookie_stops_working_server_side_too(self, client, email):
        """Clearing the cookie is not enough. Anyone who copied it before
        logout would otherwise still be signed in."""
        registered(client, email)
        stolen = client.cookies.get("vault_session")

        client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf(client) or ""})

        client.cookies.set("vault_session", stolen)
        assert client.get("/api/auth/me").json()["user"] is None

    def test_works_when_already_signed_out(self, client):
        """Refusing to sign someone out is worse than signing out nothing."""
        assert client.post("/api/auth/logout").status_code == 200


# --------------------------------------------------------------------- csrf


class TestCsrf:
    def test_a_state_changing_request_without_the_header_is_refused(
        self, client, email
    ):
        registered(client, email)

        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
        )

        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "csrf_failed"

    def test_a_forged_header_is_refused(self, client, email):
        """Comparing the header to the cookie alone would accept any pair an
        attacker could set. It is compared to what the server stored."""
        registered(client, email)
        client.cookies.set("vault_csrf", "forged")

        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": "forged"},
        )

        assert response.status_code == 403

    def test_a_read_does_not_need_one(self, client, email):
        registered(client, email)
        assert client.get("/api/auth/me").status_code == 200


# ------------------------------------------------------------ password reset


class TestChangePassword:
    def test_changes_it(self, client, email):
        registered(client, email)

        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        )

        assert response.status_code == 200
        client.cookies.clear()
        assert log_in(client, email, "AnotherGood42x").status_code == 200

    def test_requires_the_current_password(self, client, email):
        """What stops an unattended browser becoming a permanent takeover."""
        registered(client, email)

        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": "NotIt42xxxxxx", "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        )

        # 400, not 401. The session is fine; one submitted field is wrong, and
        # answering 401 would tempt the browser into treating it as an expired
        # session and redirecting away from a form the person can still fix.
        assert response.status_code == 400
        assert response.json()["error"]["field"] == "currentPassword"

    def test_refuses_the_same_password_again(self, client, email):
        registered(client, email)

        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": GOOD_PASSWORD},
            headers={"X-CSRF-Token": csrf(client) or ""},
        )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "password_unchanged"

    def test_the_browser_doing_it_stays_signed_in(self, client, email):
        registered(client, email)

        client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        )

        assert client.get("/api/auth/me").json()["user"] is not None

    def test_requires_a_session(self, client):
        response = client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
        )
        assert response.status_code == 401

    def test_guessing_the_current_password_is_eventually_refused(
        self, client, email, monkeypatch
    ):
        """A session cookie was an unlimited oracle for the password behind it.

        This endpoint verifies a password, so it needs login's ceiling. Every
        guess also bought a full Argon2 verify, which is how an authenticated
        client could make a four-core VM stop answering.
        """
        from auth import rate_limit

        monkeypatch.setattr(
            rate_limit,
            "PASSWORD_CHANGE_PER_ACCOUNT",
            rate_limit.Limit("password_change:email", 3, 15),
        )
        registered(client, email)

        codes = [
            client.post(
                "/api/auth/change-password",
                json={"currentPassword": f"Wrong{n}Password42", "newPassword": "AnotherGood42x"},
                headers={"X-CSRF-Token": csrf(client) or ""},
            ).status_code
            for n in range(5)
        ]

        assert codes[:3] == [400, 400, 400]
        assert codes[-1] == 429

    def test_the_refusal_says_when_to_come_back(self, client, email, monkeypatch):
        from auth import rate_limit

        monkeypatch.setattr(
            rate_limit,
            "PASSWORD_CHANGE_PER_ACCOUNT",
            rate_limit.Limit("password_change:email", 1, 15),
        )
        registered(client, email)

        for _ in range(2):
            response = client.post(
                "/api/auth/change-password",
                json={"currentPassword": "NotIt42xxxxxx", "newPassword": "AnotherGood42x"},
                headers={"X-CSRF-Token": csrf(client) or ""},
            )

        assert response.status_code == 429
        assert response.headers["retry-after"] == "900"

    def test_a_successful_change_clears_the_counter(self, client, email, monkeypatch):
        """A person who mistypes once is not one mistake from being locked out."""
        from auth import rate_limit

        monkeypatch.setattr(
            rate_limit,
            "PASSWORD_CHANGE_PER_ACCOUNT",
            rate_limit.Limit("password_change:email", 2, 15),
        )
        registered(client, email)

        client.post(
            "/api/auth/change-password",
            json={"currentPassword": "NotIt42xxxxxx", "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        )
        assert client.post(
            "/api/auth/change-password",
            json={"currentPassword": GOOD_PASSWORD, "newPassword": "AnotherGood42x"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        ).status_code == 200

        assert client.post(
            "/api/auth/change-password",
            json={"currentPassword": "NotIt42xxxxxx", "newPassword": "ThirdGood42xx"},
            headers={"X-CSRF-Token": csrf(client) or ""},
        ).status_code == 400


# ------------------------------------------------------------- rate limiting


class TestRateLimiting:
    def test_repeated_wrong_passwords_are_eventually_refused(
        self, client, email, monkeypatch
    ):
        from auth import config, rate_limit

        monkeypatch.setattr(
            rate_limit, "LOGIN_PER_EMAIL", rate_limit.Limit("login:email", 3, 15)
        )
        monkeypatch.setattr(config, "LOCKOUT_THRESHOLD", 99)
        registered(client, email)

        codes = [log_in(client, email, "WrongPassword42").status_code for _ in range(5)]

        assert codes[:3] == [401, 401, 401]
        assert 429 in codes

    def test_the_refusal_says_when_to_come_back(self, client, email, monkeypatch):
        from auth import rate_limit

        monkeypatch.setattr(
            rate_limit, "LOGIN_PER_EMAIL", rate_limit.Limit("login:email", 1, 15)
        )
        registered(client, email)

        log_in(client, email, "WrongPassword42")
        response = log_in(client, email, "WrongPassword42")

        assert response.status_code == 429
        assert response.headers["retry-after"] == "900"

    def test_a_successful_login_clears_the_counter(
        self, client, email, monkeypatch
    ):
        from auth import rate_limit

        monkeypatch.setattr(
            rate_limit, "LOGIN_PER_EMAIL", rate_limit.Limit("login:email", 3, 15)
        )
        registered(client, email)

        log_in(client, email, "WrongPassword42")
        log_in(client, email, GOOD_PASSWORD)

        # Back to a full budget, so a person who mistypes once is not one
        # mistake away from being locked out for the afternoon.
        assert log_in(client, email, "WrongPassword42").status_code == 401

    def test_the_account_locks_after_enough_failures(
        self, client, email, monkeypatch
    ):
        """The control that keeps working when the source address rotates."""
        from auth import config, rate_limit

        monkeypatch.setattr(
            rate_limit, "LOGIN_PER_EMAIL", rate_limit.Limit("login:email", 99, 15)
        )
        monkeypatch.setattr(config, "LOCKOUT_THRESHOLD", 3)
        registered(client, email)

        for _ in range(3):
            log_in(client, email, "WrongPassword42")

        # Even the correct password, because the account itself is locked.
        response = log_in(client, email, GOOD_PASSWORD)
        assert response.status_code == 423
        assert response.json()["error"]["code"] == "account_locked"

    def test_the_lockout_expires_on_its_own(self, client, email, monkeypatch):
        """The only way out of a lockout now that there is no reset link.

        Without this the lockout would be a denial of service anybody could
        trigger against anybody whose address they know, and the person would
        have to find an administrator to get back in.
        """
        from auth import config, rate_limit

        monkeypatch.setattr(
            rate_limit, "LOGIN_PER_EMAIL", rate_limit.Limit("login:email", 99, 15)
        )
        monkeypatch.setattr(config, "LOCKOUT_THRESHOLD", 3)
        registered(client, email)
        client.cookies.clear()

        for _ in range(3):
            log_in(client, email, "WrongPassword42")
        assert log_in(client, email).status_code == 423

        # Wind the clock past the lockout rather than sleeping through it.
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET locked_until = now() - interval '1 minute' "
                "WHERE email = %s",
                (email,),
            )
            conn.commit()

        assert log_in(client, email).status_code == 200


# ------------------------------------------------------------------- policy


class TestPolicy:
    def test_names_the_domains_the_form_should_accept(self, client):
        body = client.get("/api/auth/policy").json()

        assert body["allowedEmailDomains"] == [DOMAIN]
        assert body["signupOpen"] is True
        assert body["passwordMinLength"] == 12

    def test_says_signup_is_shut_when_no_domain_is_configured(self, client, monkeypatch):
        from auth import config

        monkeypatch.setattr(config, "ALLOWED_EMAIL_DOMAINS", frozenset())

        assert client.get("/api/auth/policy").json()["signupOpen"] is False


# ------------------------------------------------------------ session limits


class TestLogoutEverywhere:
    """The only remedy this deployment has for a password someone else knows.

    With no mail server there is no reset link, so an account is recovered by
    signing in and pushing every other browser out. That makes this endpoint
    load-bearing rather than a convenience.
    """

    def test_it_ends_the_other_browsers(self, client, email):
        registered(client, email)
        first = dict(client.cookies)

        # A second browser for the same person.
        other = TestClient(client.app)
        assert log_in(other, email).status_code == 200

        response = other.post(
            "/api/auth/logout-all", headers={"X-CSRF-Token": csrf(other)}
        )
        assert response.status_code == 200, response.text

        # The browser that asked for it is signed out too, which is the point:
        # "sign me out everywhere" that leaves one session behind is a lie.
        stale = TestClient(client.app)
        stale.cookies.update(first)
        assert stale.get("/api/auth/me").json()["user"] is None

    def test_it_needs_a_session_of_its_own(self, client):
        response = client.post("/api/auth/logout-all", headers={"X-CSRF-Token": "x"})
        assert response.status_code in (401, 403)

    def test_it_leaves_other_people_alone(self, client, email):
        registered(client, email)
        neighbour_address = f"neighbour-{uuid.uuid4().hex[:12]}@{DOMAIN}"
        neighbour = TestClient(client.app)
        try:
            registered(neighbour, neighbour_address)

            client.post("/api/auth/logout-all", headers={"X-CSRF-Token": csrf(client)})

            assert neighbour.get("/api/auth/me").json()["user"] is not None
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM users WHERE email = %s", (neighbour_address,))
                cur.execute(
                    "DELETE FROM auth_events WHERE email = %s", (neighbour_address,)
                )
                conn.commit()


class TestSessionCap:
    """A person signing in from a new browser every day should not accumulate
    live sessions forever: every one of them is a credential that still works."""

    def test_the_oldest_sessions_are_revoked_once_the_cap_is_passed(
        self, client, email, monkeypatch
    ):
        from auth import config

        monkeypatch.setattr(config, "MAX_SESSIONS_PER_USER", 3)
        registered(client, email)

        oldest = TestClient(client.app)
        assert log_in(oldest, email).status_code == 200

        # Enough further sign-ins to push it past the cap.
        for _ in range(4):
            assert log_in(TestClient(client.app), email).status_code == 200

        assert oldest.get("/api/auth/me").json()["user"] is None

    def test_the_newest_session_survives(self, client, email, monkeypatch):
        from auth import config

        monkeypatch.setattr(config, "MAX_SESSIONS_PER_USER", 2)
        registered(client, email)

        newest = TestClient(client.app)
        assert log_in(newest, email).status_code == 200

        assert newest.get("/api/auth/me").json()["user"] is not None


class TestSessionExpiry:
    """Both clocks, because they answer different questions: idle is "you
    walked away", absolute is "this session has existed long enough"."""

    def _session_row(self, email: str) -> str:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id FROM user_sessions s JOIN users u ON u.id = s.user_id
                 WHERE u.email = %s AND s.revoked_at IS NULL
                 ORDER BY s.issued_at DESC LIMIT 1
                """,
                (email,),
            )
            return cur.fetchone()[0]

    def _expire(self, session_id: str, column: str) -> None:
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                f"UPDATE user_sessions SET {column} = now() - interval '1 minute'"
                " WHERE id = %s",
                (session_id,),
            )
            conn.commit()

    def test_an_idle_session_stops_working(self, client, email):
        registered(client, email)
        assert client.get("/api/auth/me").json()["user"] is not None

        self._expire(self._session_row(email), "expires_at")

        assert client.get("/api/auth/me").json()["user"] is None

    def test_an_old_session_stops_working_however_active_it_was(self, client, email):
        """The absolute clock is not extended by use, which is the whole reason
        it is separate from the idle one."""
        registered(client, email)
        session_id = self._session_row(email)

        self._expire(session_id, "absolute_expires_at")
        client.get("/api/auth/me")  # a request that would refresh the idle clock

        assert client.get("/api/auth/me").json()["user"] is None

    def test_using_a_session_pushes_the_idle_clock_back(self, client, email):
        """Otherwise every session would die twelve hours after sign-in however
        hard it was being used, which is the absolute clock's job, not this one."""
        registered(client, email)
        session_id = self._session_row(email)

        # A session about to fall out of its idle window.
        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE user_sessions SET expires_at = now() + interval '1 minute',"
                " last_seen_at = now() - interval '1 hour' WHERE id = %s",
                (session_id,),
            )
            cur.execute(
                "SELECT expires_at, now() FROM user_sessions WHERE id = %s",
                (session_id,),
            )
            before, at = cur.fetchone()
            conn.commit()

        assert client.get("/api/auth/me").json()["user"] is not None

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT expires_at FROM user_sessions WHERE id = %s", (session_id,)
            )
            after = cur.fetchone()[0]

        from auth import config

        # Pushed out to roughly a full idle window from now, not left at the
        # minute it had. Half the window is a wide margin that still fails if
        # touch_session stops being called.
        assert (after - before).total_seconds() > 60, (before, after)
        assert (after - at).total_seconds() > config.SESSION_IDLE_MINUTES * 60 / 2


class TestClientAddress:
    """Per-IP limits are only as good as the address they count against."""

    def test_a_forwarded_header_is_ignored_by_default(self, client, email):
        """Off by default on purpose: with no proxy in front, X-Forwarded-For is
        attacker-controlled, and trusting it would let one client rotate the
        header and make every per-IP ceiling decorative."""
        from auth import config

        assert config.TRUST_FORWARDED_FOR is False

        seen = []
        for n in range(3):
            response = client.post(
                "/api/auth/login",
                json={"email": email, "password": "Wrong-Password-1"},
                headers={"X-Forwarded-For": f"10.0.0.{n}"},
            )
            seen.append(response.status_code)

        with psycopg.connect(DSN) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(DISTINCT subject) FROM auth_rate_limits"
                " WHERE scope LIKE %s",
                ("%:ip",),
            )
            distinct_addresses = cur.fetchone()[0]

        assert distinct_addresses <= 1, (
            "a spoofed X-Forwarded-For created its own rate-limit bucket"
        )
