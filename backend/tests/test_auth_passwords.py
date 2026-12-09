"""Hashing, and the two behaviours that are easy to lose in a refactor.

Argon2 is slow on purpose, so this file uses the cheapest parameters the
library will take. It is testing the wrapper, not the algorithm.
"""

from __future__ import annotations

import time

import pytest

from auth.passwords import Argon2Hasher


@pytest.fixture(scope="module")
def hasher():
    # Deliberately weak. These parameters are for a test suite, never a
    # deployment; config.validate() refuses anything this low.
    return Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1)


class TestHashing:
    def test_verifies_the_right_password(self, hasher):
        encoded = hasher.hash("CorrectHorse42")
        assert hasher.verify(encoded, "CorrectHorse42")

    def test_rejects_the_wrong_password(self, hasher):
        encoded = hasher.hash("CorrectHorse42")
        assert not hasher.verify(encoded, "CorrectHorse43")

    def test_the_hash_is_not_the_password(self, hasher):
        encoded = hasher.hash("CorrectHorse42")
        assert "CorrectHorse42" not in encoded

    def test_the_same_password_hashes_differently_every_time(self, hasher):
        """Salted. Two people who pick the same password must not be visibly
        the same in a stolen table."""
        assert hasher.hash("CorrectHorse42") != hasher.hash("CorrectHorse42")

    def test_it_is_argon2id(self, hasher):
        assert hasher.hash("CorrectHorse42").startswith("$argon2id$")

    def test_a_unicode_password_survives_the_round_trip(self, hasher):
        password = "Paßwort-Ω-42-Ünïcode"
        assert hasher.verify(hasher.hash(password), password)


class TestBadInput:
    """A corrupt row is a failed login, not a 500 that confirms the row exists."""

    @pytest.mark.parametrize(
        "encoded", ["", "not-a-hash", "$argon2id$broken", "$2b$12$bcrypt-shaped"]
    )
    def test_a_malformed_hash_returns_false_rather_than_raising(self, hasher, encoded):
        assert hasher.verify(encoded, "anything") is False

    def test_an_empty_password_against_a_real_hash_is_just_wrong(self, hasher):
        assert not hasher.verify(hasher.hash("CorrectHorse42"), "")


class TestRehash:
    def test_says_yes_when_the_parameters_have_risen(self, hasher):
        weak = Argon2Hasher(time_cost=1, memory_kib=8192, parallelism=1)
        strong = Argon2Hasher(time_cost=3, memory_kib=16384, parallelism=1)
        assert strong.needs_rehash(weak.hash("CorrectHorse42"))

    def test_says_no_for_a_hash_at_current_parameters(self, hasher):
        assert not hasher.needs_rehash(hasher.hash("CorrectHorse42"))

    def test_says_yes_for_something_it_cannot_read(self, hasher):
        assert hasher.needs_rehash("garbage")


class TestDummyVerify:
    def test_costs_about_as_much_as_a_real_verify(self, hasher):
        """The defence against reading the staff list off the login form.

        Without this, an address with no account answers in microseconds and one
        with an account answers in milliseconds, and the difference is the
        answer to "does this person work here".

        The bound is loose because this runs on shared CI hardware. It is
        checking an order of magnitude, not a benchmark.
        """
        encoded = hasher.hash("CorrectHorse42")

        started = time.perf_counter()
        for _ in range(5):
            hasher.verify(encoded, "CorrectHorse43")
        real = time.perf_counter() - started

        started = time.perf_counter()
        for _ in range(5):
            hasher.dummy_verify()
        dummy = time.perf_counter() - started

        assert dummy > real / 4, f"dummy {dummy:.4f}s is too cheap next to {real:.4f}s"

    def test_never_raises(self, hasher):
        hasher.dummy_verify()
