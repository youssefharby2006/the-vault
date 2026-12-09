"""Turning a password into something safe to store, behind an interface.

Argon2id is the choice (constraint 13), and `Argon2Hasher` is the only place
that knows it. Everything else depends on `PasswordHasher`, so replacing the
algorithm is one class, not a search across the codebase (NFR-4).

Two behaviours here are load bearing and easy to lose in a refactor:

  * `verify` returns False on a malformed hash rather than raising, so a
    corrupt row is a failed login and not a 500 that tells an attacker the row
    exists.
  * `dummy_verify` burns the same work as a real check. Without it, an address
    that has no account answers measurably faster than one that does, and the
    signup form's "that email is taken" refusal becomes readable from timing on
    the login form instead.
"""

from __future__ import annotations

from typing import Protocol

from argon2 import PasswordHasher as _Argon2
from argon2 import extract_parameters
from argon2.exceptions import (
    HashingError,
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from argon2.low_level import Type

from auth import config


class PasswordHasher(Protocol):
    """What the rest of the code needs from a hashing scheme."""

    def hash(self, password: str) -> str:
        """Return an encoded hash that `verify` will accept."""
        ...

    def verify(self, encoded: str, password: str) -> bool:
        """True when `password` produced `encoded`. Never raises on bad input."""
        ...

    def needs_rehash(self, encoded: str) -> bool:
        """True when `encoded` was made with weaker parameters than current."""
        ...

    def dummy_verify(self) -> None:
        """Spend the cost of a verify against nothing, to level the timing."""
        ...


class Argon2Hasher:
    """Argon2id, with parameters a deployment can lower if memory binds.

    The defaults are OWASP's lower profile rather than the library's own, for
    the reason spelled out in config.py: this runs on the one machine that is
    also holding the model.
    """

    def __init__(
        self,
        *,
        time_cost: int = config.ARGON2_TIME_COST,
        memory_kib: int = config.ARGON2_MEMORY_KIB,
        parallelism: int = config.ARGON2_PARALLELISM,
    ) -> None:
        self._hasher = _Argon2(
            time_cost=time_cost,
            memory_cost=memory_kib,
            parallelism=parallelism,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        # Verified by dummy_verify. A constant, so no work is done per call
        # beyond the hashing itself, and the password below is never a real
        # one because it is longer than PASSWORD_MAX_LENGTH allows.
        self._dummy_hash = self._hasher.hash("x" * 256)

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, encoded: str, password: str) -> bool:
        try:
            return self._hasher.verify(encoded, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
        except HashingError:
            # Out of memory while hashing, which on a machine this loaded is a
            # real possibility. A failed login is the honest answer; it is not
            # a reason to let anyone in.
            return False

    def needs_rehash(self, encoded: str) -> bool:
        """True only when this hash was made with WEAKER parameters than current.

        argon2's own `check_needs_rehash` is direction-agnostic: it says yes
        whenever the parameters differ, including when the configured ones are
        weaker. Rehashing on login then rewrote a strong stored hash down to a
        weaker profile the moment an operator lowered the Argon2 settings to fit
        memory (which config.py explicitly permits). So compare, and upgrade
        only: rehash when current is at least as strong in every dimension and
        stronger in at least one, never when current is weaker in any.
        """
        try:
            stored = extract_parameters(encoded)
        except (InvalidHashError, ValueError):
            # Unreadable, so it cannot be verified against either. Saying yes
            # means the next successful login replaces it, and there will not
            # be a successful login, which is correct.
            return True

        current = self._hasher
        dimensions = (
            (current.time_cost, stored.time_cost),
            (current.memory_cost, stored.memory_cost),
            (current.parallelism, stored.parallelism),
        )
        weaker_anywhere = any(now < was for now, was in dimensions)
        stronger_anywhere = any(now > was for now, was in dimensions)
        return stronger_anywhere and not weaker_anywhere

    def dummy_verify(self) -> None:
        try:
            self._hasher.verify(self._dummy_hash, "not the password")
        except Exception:
            # The point is the elapsed time, not the answer.
            pass


# One instance. Argon2's own object holds only parameters, so sharing it is
# free and avoids re-deriving the dummy hash on every request.
default_hasher: PasswordHasher = Argon2Hasher()
