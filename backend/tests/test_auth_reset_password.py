"""The administrator's password reset: same rules, same hash, sessions ended.

No database: the store is replaced by a recorder.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from auth import reset_password
from auth.passwords import Argon2Hasher

GOOD = "Harbour7Lights"


class FakeStore:
    def __init__(self, user=None):
        self.user = user
        self.password_hash = None
        self.revoked_for = None
        self.events = []

    def find_by_email(self, email):
        return self.user if self.user and self.user.email == email else None

    def set_password_and_revoke(self, user_id, password_hash, *, except_session_id=None):
        self.password_hash = password_hash
        self.revoked_for = user_id
        return 3

    def record_event(self, **kwargs):
        self.events.append(kwargs)


@pytest.fixture
def fake(monkeypatch):
    store = FakeStore(SimpleNamespace(id="u1", email="sam@meticulosity.ae"))
    monkeypatch.setattr(reset_password, "store", store)
    return store


def run(email, answers):
    typed = iter(answers)
    said = []
    code = reset_password.reset(email, ask=lambda _prompt: next(typed), out=said.append)
    return code, " ".join(said)


def test_a_reset_sets_a_real_hash_and_ends_every_session(fake):
    code, said = run("  Sam@Meticulosity.ae ", [GOOD, GOOD])

    assert code == 0
    assert Argon2Hasher().verify(fake.password_hash, GOOD)
    assert fake.revoked_for == "u1"
    assert fake.events[0]["event"] == "password_reset_by_admin"
    assert "3 session(s) ended" in said
    assert GOOD not in said, "the password is never printed"


def test_an_unknown_account_changes_nothing(fake):
    code, said = run("nobody@meticulosity.ae", [GOOD, GOOD])

    assert code == 1 and "No account" in said
    assert fake.password_hash is None


def test_a_password_that_breaks_the_rules_is_refused(fake):
    code, said = run("sam@meticulosity.ae", ["short"])

    assert code == 2 and said
    assert fake.password_hash is None and fake.revoked_for is None


def test_a_mistyped_confirmation_changes_nothing(fake):
    code, said = run("sam@meticulosity.ae", [GOOD, GOOD + "x"])

    assert code == 2 and "do not match" in said
    assert fake.password_hash is None


def test_the_password_is_never_an_argument():
    with pytest.raises(SystemExit):
        reset_password.main(["sam@meticulosity.ae", GOOD])
