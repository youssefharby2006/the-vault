"""Everything about authentication a deployment gets to decide.

Read once at import, like clickup/config.py, so a misconfiguration fails at
startup with a readable message rather than on the first login attempt.

Defaults are chosen to be safe on a machine nobody has configured yet, which
means two of them are deliberately inconvenient:

  * ALLOWED_EMAIL_DOMAINS is empty, and an empty allowlist refuses every signup.
    A default of "any address on the internet" is not a default, it is a hole.
  * COOKIE_SECURE is on, so the session cookie will not travel over plain HTTP.
    Local development sets AUTH_COOKIE_SECURE=0 explicitly and knows it has.
"""

from __future__ import annotations

import os


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _csv(name: str, default: str = "") -> tuple[str, ...]:
    return tuple(
        part.strip()
        for part in os.environ.get(name, default).split(",")
        if part.strip()
    )


# --------------------------------------------------------------- enforcement

# Whether the answering endpoints require a signed-in user. On by default:
# "every endpoint token-gated" is a stated constraint, and a gate that defaults
# to off is not a gate. The switch exists so a developer can run the retrieval
# stack without a database full of users, and it is loud in /api/health.
ENFORCE = _bool("AUTH_ENFORCE", True)

# Whether an account must prove its address before it can sign in. On by
# default: an unverified address is an unproven claim, and the whole point of
# the domain allowlist is that the address means something.

# --------------------------------------------------------------- who may join

# Company domains permitted to hold an account, comma separated and compared
# case-insensitively. Empty refuses every signup, which is the correct failure
# for a control whose entire job is to say no.
#
# Subdomains are not implied: "example.com" does not admit "mail.example.com".
# List both if both are real.
#
# "*" admits any address. It has to be written out, so opening signups to the
# whole internet is a decision somebody made rather than a field left blank.
ANY_DOMAIN = "*"
ALLOWED_EMAIL_DOMAINS = frozenset(
    domain.lower().lstrip("@") for domain in _csv("AUTH_ALLOWED_EMAIL_DOMAINS")
)

# The first account created gets this role, so a fresh deployment has an
# administrator without a manual UPDATE. Every later account is an employee.
BOOTSTRAP_FIRST_USER_AS_ADMIN = _bool("AUTH_BOOTSTRAP_ADMIN", True)

# ------------------------------------------------------------------- sessions

COOKIE_NAME = os.environ.get("AUTH_COOKIE_NAME", "vault_session")
CSRF_COOKIE_NAME = os.environ.get("AUTH_CSRF_COOKIE_NAME", "vault_csrf")
CSRF_HEADER_NAME = os.environ.get("AUTH_CSRF_HEADER_NAME", "X-CSRF-Token")

# Sent only over HTTPS unless a deployment says otherwise. Turning this off is a
# decision about a machine, not about the product.
COOKIE_SECURE = _bool("AUTH_COOKIE_SECURE", True)

# Lax, not Strict: Strict drops the cookie on a top-level navigation that came
# from anywhere else, so following a link to the app would land you signed out.
# Lax still withholds it from cross-site POSTs, which is the shape every
# state-changing endpoint here has. The CSRF token is the actual defence; this
# is the second lock on the same door.
COOKIE_SAMESITE = os.environ.get("AUTH_COOKIE_SAMESITE", "lax").lower()

# Empty means host-only, which is what a LAN deployment wants. Set it only to
# share a session across subdomains, and understand that every subdomain then
# gets to read it.
COOKIE_DOMAIN = os.environ.get("AUTH_COOKIE_DOMAIN", "").strip()

# Idle timeout. Extended each time the session is used, so a consultant working
# through an afternoon is not signed out mid-call.
SESSION_IDLE_MINUTES = _int("AUTH_SESSION_IDLE_MINUTES", 12 * 60)

# Hard ceiling. Use does not extend it, so a stolen cookie has a last day.
SESSION_ABSOLUTE_HOURS = _int("AUTH_SESSION_ABSOLUTE_HOURS", 7 * 24)

# Sessions per account. Past this the oldest is revoked, so a shared laptop or a
# scripted login loop cannot grow the table without bound.
MAX_SESSIONS_PER_USER = _int("AUTH_MAX_SESSIONS_PER_USER", 10)

# Where the browser should land. The address a person actually types, not the
# container's.
APP_BASE_URL = os.environ.get("AUTH_APP_BASE_URL", "http://localhost:5173").rstrip("/")

# ------------------------------------------------------------- rate limiting

# Per address and per account, both, because either alone is trivially evaded:
# an attacker with one address and many accounts, or many addresses and one
# account.
LOGIN_MAX_PER_EMAIL = _int("AUTH_LOGIN_MAX_PER_EMAIL", 8)
LOGIN_MAX_PER_IP = _int("AUTH_LOGIN_MAX_PER_IP", 30)
LOGIN_WINDOW_MINUTES = _int("AUTH_LOGIN_WINDOW_MINUTES", 15)

# After this many consecutive failures the account itself is locked for a while,
# which is the control that keeps working when the source address rotates.
LOCKOUT_THRESHOLD = _int("AUTH_LOCKOUT_THRESHOLD", 5)
LOCKOUT_MINUTES = _int("AUTH_LOCKOUT_MINUTES", 15)

SIGNUP_MAX_PER_IP = _int("AUTH_SIGNUP_MAX_PER_IP", 5)
SIGNUP_WINDOW_MINUTES = _int("AUTH_SIGNUP_WINDOW_MINUTES", 60)

# Changing a password needs the current one, so the endpoint verifies a
# password exactly as login does and needs the same ceiling. Without one a
# stolen session cookie was an unlimited guessing oracle for the password
# behind it, and every guess ran a full Argon2 verify, which on a four-core
# VM is also how you make the API stop answering. Higher than login's,
# because the person here has already proved who they are and a typo in a
# password manager is the usual cause.
PASSWORD_CHANGE_MAX_PER_ACCOUNT = _int("AUTH_PASSWORD_CHANGE_MAX_PER_ACCOUNT", 10)
PASSWORD_CHANGE_MAX_PER_IP = _int("AUTH_PASSWORD_CHANGE_MAX_PER_IP", 30)
PASSWORD_CHANGE_WINDOW_MINUTES = _int("AUTH_PASSWORD_CHANGE_WINDOW_MINUTES", 15)

# Trust X-Forwarded-For for the client address. Off by default: with no proxy
# in front, that header is attacker-controlled and every per-IP limit above
# becomes decorative. Turn it on only when something the deployment controls is
# setting it.
TRUST_FORWARDED_FOR = _bool("AUTH_TRUST_FORWARDED_FOR", False)

# How many trusted proxies sit between this process and the client. The address
# is read that many entries from the RIGHT of X-Forwarded-For, because each
# proxy appends the peer it saw: the right-most entry is the one the nearest
# trusted proxy added, and anything further left is client-supplied and forged.
# 1 is the single-reverse-proxy case (nginx, Caddy, an ingress, tailscale
# serve). Only consulted when TRUST_FORWARDED_FOR is on.
TRUSTED_PROXY_COUNT = max(1, _int("AUTH_TRUSTED_PROXY_COUNT", 1))

# ------------------------------------------------------------------- hashing

# Argon2id (constraint 13). Parameters are OWASP's lower recommended profile:
# m=19 MiB, t=2, p=1.
#
# The reason not to take argon2-cffi's own defaults (64 MiB, 4 lanes) is the
# memory budget: every concurrent login holds its working memory at once, on the
# same machine that is holding a quantised LLM, an embedding model and two
# indexes. Five concurrent logins at 64 MiB and 4 threads each is both memory
# and CPU taken directly from the answer a consultant is waiting on.
ARGON2_TIME_COST = _int("AUTH_ARGON2_TIME_COST", 2)
ARGON2_MEMORY_KIB = _int("AUTH_ARGON2_MEMORY_KIB", 19456)
ARGON2_PARALLELISM = _int("AUTH_ARGON2_PARALLELISM", 1)

# --------------------------------------------------------------- transport

# Browsers refuse a wildcard origin on a credentialed request, so the list has
# to be explicit once cookies are involved. These are the dev origins; a
# deployment names its own.
CORS_ORIGINS = _csv(
    "AUTH_CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173",
)

# Answer plain HTTP with a redirect to HTTPS. Off by default because the usual
# arrangement terminates TLS in front of this process, and a second redirect
# there is at best noise and at worst a loop.
REQUIRE_HTTPS = _bool("AUTH_REQUIRE_HTTPS", False)

# Sent only on responses that already arrived over HTTPS. Two years, which is
# the value the preload lists ask for.
HSTS_MAX_AGE = _int("AUTH_HSTS_MAX_AGE", 63072000)


def validate() -> None:
    """Refuse to start in a configuration that is quietly unsafe.

    Called from the API's startup handler. Every failure here is one that would
    otherwise show up as a security property nobody has, rather than as an
    error.
    """
    problems: list[str] = []

    if COOKIE_SAMESITE not in {"lax", "strict", "none"}:
        problems.append(
            f"AUTH_COOKIE_SAMESITE must be lax, strict or none, got {COOKIE_SAMESITE!r}"
        )

    if COOKIE_SAMESITE == "none" and not COOKIE_SECURE:
        # Browsers reject this pairing outright, so the session cookie would be
        # dropped and every request would look signed out.
        problems.append("AUTH_COOKIE_SAMESITE=none requires AUTH_COOKIE_SECURE=1")

    if ARGON2_MEMORY_KIB < 8192 or ARGON2_TIME_COST < 1 or ARGON2_PARALLELISM < 1:
        problems.append(
            "Argon2 parameters are below the minimum worth having "
            "(m>=8192 KiB, t>=1, p>=1)"
        )

    if problems:
        raise RuntimeError("Auth configuration is unusable:\n  - " + "\n  - ".join(problems))


def signup_open() -> bool:
    """Whether an allowlist exists at all. Empty means every signup is refused."""
    return bool(ALLOWED_EMAIL_DOMAINS)


def any_domain_allowed() -> bool:
    """Whether the allowlist is "*", which admits every address."""
    return ANY_DOMAIN in ALLOWED_EMAIL_DOMAINS
