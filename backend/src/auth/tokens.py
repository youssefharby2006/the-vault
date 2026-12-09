"""Making secrets, and storing them in a form that is useless if stolen.

Three kinds of secret leave this process:

    a session cookie          proves a browser is a signed-in person
    a CSRF token              proves a request came from our own page
    an emailed link token     proves someone can read a mailbox

All three are 256 bits from the OS CSPRNG, url-safe encoded, and stored only as
a SHA-256 digest. Plain SHA-256 is the right choice here and would be the wrong
choice for a password: there is nothing to guess, so there is nothing to slow
down, and a session lookup happens on every single request.

`constant_time_equals` is exported because comparing a submitted CSRF token to a
stored one with `==` leaks its prefix through timing.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

# 32 bytes, url-safe base64 encoded, so it survives a cookie, a query string and
# a copy-paste out of an email client without escaping.
TOKEN_BYTES = 32


def new_secret() -> str:
    """A fresh secret to hand to a browser or put in a link."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_secret(secret: str) -> str:
    """The form that goes in the database. One-way, deterministic, unsalted.

    Unsalted on purpose. A salt defends against precomputation over a small
    input space, and the input here is 256 random bits. Determinism is what
    makes a session lookup a single indexed read.
    """
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    """Compare two secrets without leaking where they first differ."""
    return hmac.compare_digest(left, right)
