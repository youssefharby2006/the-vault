"""Regression tests for the auth stress-test fixes (2026-09-15).

Each test asserts the FIXED behaviour, so it fails against the code as it was
before the fix and passes after. The DB-backed ones skip when no PostgreSQL is
reachable, like the rest of the auth suite; the unit ones always run.
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from auth import config, deps, store
from auth.middleware import SecurityHeadersMiddleware
from auth.passwords import Argon2Hasher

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


needs_db = pytest.mark.skipif(not database_is_up(), reason="no database")


def _request(*, xff: str | None, peer: str = "203.0.113.9"):
    headers = {"x-forwarded-for": xff} if xff is not None else {}
    return SimpleNamespace(
        headers=headers,
        client=SimpleNamespace(host=peer),
    )


# ------------------------------------------------- finding 1: X-Forwarded-For


class TestClientIpReadsFromTheRight:
    def test_a_client_forged_leftmost_entry_is_ignored(self, monkeypatch):
        monkeypatch.setattr(config, "TRUST_FORWARDED_FOR", True)
        monkeypatch.setattr(config, "TRUSTED_PROXY_COUNT", 1)
        # The client sent "1.2.3.4"; the one trusted proxy appended the real
        # peer on the right. The right-hand entry is the address to trust.
        ip = deps.client_ip(_request(xff="1.2.3.4, 70.70.70.70"))
        assert ip == "70.70.70.70"

    def test_two_trusted_proxies_take_the_second_from_the_right(self, monkeypatch):
        monkeypatch.setattr(config, "TRUST_FORWARDED_FOR", True)
        monkeypatch.setattr(config, "TRUSTED_PROXY_COUNT", 2)
        ip = deps.client_ip(_request(xff="1.2.3.4, 55.55.55.55, 70.70.70.70"))
        assert ip == "55.55.55.55"

    def test_too_few_hops_falls_back_to_the_socket_peer(self, monkeypatch):
        monkeypatch.setattr(config, "TRUST_FORWARDED_FOR", True)
        monkeypatch.setattr(config, "TRUSTED_PROXY_COUNT", 2)
        # Only one entry but two proxies expected: the chain cannot vouch for it.
        ip = deps.client_ip(_request(xff="1.2.3.4", peer="9.9.9.9"))
        assert ip == "9.9.9.9"

    def test_header_ignored_when_not_trusted(self, monkeypatch):
        monkeypatch.setattr(config, "TRUST_FORWARDED_FOR", False)
        ip = deps.client_ip(_request(xff="1.2.3.4, 70.70.70.70", peer="9.9.9.9"))
        assert ip == "9.9.9.9"


# ------------------------------------------------- finding 4: rehash never weakens


class TestNeedsRehashNeverWeakens:
    def test_a_weaker_config_does_not_rehash_a_strong_hash(self):
        strong = Argon2Hasher(time_cost=3, memory_kib=65536, parallelism=1)
        weak = Argon2Hasher(time_cost=2, memory_kib=19456, parallelism=1)
        encoded = strong.hash("Harbour7Lights")
        assert weak.needs_rehash(encoded) is False

    def test_a_stronger_config_does_rehash(self):
        weak = Argon2Hasher(time_cost=2, memory_kib=19456, parallelism=1)
        strong = Argon2Hasher(time_cost=3, memory_kib=65536, parallelism=1)
        encoded = weak.hash("Harbour7Lights")
        assert strong.needs_rehash(encoded) is True

    def test_the_same_config_does_not_rehash(self):
        hasher = Argon2Hasher(time_cost=2, memory_kib=19456, parallelism=1)
        assert hasher.needs_rehash(hasher.hash("Harbour7Lights")) is False

    def test_an_unreadable_hash_reports_true(self):
        assert Argon2Hasher().needs_rehash("not a hash") is True


# ------------------------------------------------- finding F2: no redirect loop


def _https_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/x")
    def x() -> PlainTextResponse:
        return PlainTextResponse("ok")

    return app


class TestHttpsRedirectDoesNotLoop:
    def test_plain_http_at_the_edge_still_redirects(self, monkeypatch):
        monkeypatch.setattr(config, "REQUIRE_HTTPS", True)
        client = TestClient(_https_app(), follow_redirects=False)
        resp = client.get("/x")
        assert resp.status_code == 307
        assert resp.headers["location"].startswith("https://")

    def test_a_forwarded_proto_header_stops_the_redirect(self, monkeypatch):
        monkeypatch.setattr(config, "REQUIRE_HTTPS", True)
        client = TestClient(_https_app(), follow_redirects=False)
        # A proxy is terminating TLS and forwarding plain HTTP. Redirecting here
        # too would loop, so the app must not.
        resp = client.get("/x", headers={"x-forwarded-proto": "http"})
        assert resp.status_code == 200


# ------------------------------------------------- finding 2: lockout resets


def _make_user() -> str:
    email = f"fix-{uuid.uuid4().hex}@example-test.com"
    user = store.create_user(
        email=email,
        email_domain="example-test.com",
        full_name="Fix Test",
        password_hash=Argon2Hasher().hash("Harbour7Lights"),
        role="employee",
    )
    return user.id


def _expire_lock(user_id: str) -> None:
    with psycopg.connect(DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET locked_until = now() - interval '1 minute' WHERE id = %s",
            (user_id,),
        )
        conn.commit()


def _read(user_id: str) -> dict:
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT failed_logins, locked_until FROM users WHERE id = %s", (user_id,)
        )
        return cur.fetchone()


@needs_db
class TestLockoutResetsAfterExpiry:
    def test_a_failure_after_the_lock_expires_starts_fresh(self):
        user_id = _make_user()
        try:
            for _ in range(3):
                store.record_login_failure(user_id, threshold=3, lock_minutes=15)
            assert _read(user_id)["locked_until"] is not None  # locked

            _expire_lock(user_id)

            # The next wrong guess must NOT re-lock at one failure: it starts a
            # new count instead of sitting forever one guess from re-locking.
            store.record_login_failure(user_id, threshold=3, lock_minutes=15)
            after = _read(user_id)
            assert after["failed_logins"] == 1
            assert after["locked_until"] is None
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
                conn.commit()


# ------------------------------------------------- finding 6: atomic set+revoke


@needs_db
class TestSetPasswordAndRevokeIsAtomic:
    def test_it_sets_the_hash_and_revokes_all_but_the_kept_session(self):
        user_id = _make_user()
        try:
            keep_hash = "keep-" + uuid.uuid4().hex
            other_hash = "other-" + uuid.uuid4().hex
            keep = store.create_session(
                user_id=user_id,
                token_hash=keep_hash,
                csrf_hash=uuid.uuid4().hex,
                idle_minutes=720,
                absolute_hours=168,
                user_agent="t",
                ip="",
            )
            store.create_session(
                user_id=user_id,
                token_hash=other_hash,
                csrf_hash=uuid.uuid4().hex,
                idle_minutes=720,
                absolute_hours=168,
                user_agent="t",
                ip="",
            )

            new_hash = Argon2Hasher().hash("Newpass9Word")
            revoked = store.set_password_and_revoke(
                user_id, new_hash, except_session_id=keep.id
            )

            assert revoked == 1
            # The kept session still loads; the other does not.
            assert store.load_session(keep_hash) is not None
            assert store.load_session(other_hash) is None
            # The password really changed.
            fresh = store.find_by_email_with_hash(_email_of(user_id))
            assert Argon2Hasher().verify(fresh.password_hash, "Newpass9Word")
        finally:
            with psycopg.connect(DSN) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
                conn.commit()


def _email_of(user_id: str) -> str:
    with psycopg.connect(DSN, row_factory=psycopg.rows.dict_row) as conn, conn.cursor() as cur:
        cur.execute("SELECT email FROM users WHERE id = %s", (user_id,))
        return cur.fetchone()["email"]
