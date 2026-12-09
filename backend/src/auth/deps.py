"""The dependency every protected endpoint uses, and the cookie plumbing.

Split from the router so that gating `/api/ask` does not mean importing the
whole auth API into api.py. The router imports this; api.py imports this;
neither imports the other.

Two things live here that are easy to get wrong elsewhere:

  * **The client address.** `request.client.host` is the socket peer, which
    behind a proxy is the proxy. X-Forwarded-For is trusted only when a
    deployment says something it controls is setting it, because otherwise it
    is a header the attacker writes and every per-IP limit becomes decorative.
  * **The CSRF check.** Double submit: a value in a readable cookie must be
    echoed in a header. A cross-origin page can cause the browser to send the
    cookie but cannot read it to build the header.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import Depends, HTTPException, Request, Response, status

from auth import config, tokens
from auth.model import Authenticated
from auth.service import RequestContext, get_service

log = logging.getLogger(__name__)

# Methods that cannot change anything, so they need no CSRF token. HEAD and
# OPTIONS are here because a browser sends them on its own.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def client_ip(request: Request) -> str:
    """The caller's address, as far as this deployment can honestly tell."""
    if config.TRUST_FORWARDED_FOR:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            # Count from the RIGHT, not the left. Each proxy appends the peer it
            # received the connection from, so the right-most entry is the one
            # the nearest trusted proxy added and everything to its left is
            # client-supplied. With N trusted proxies the real client is the Nth
            # entry from the right; taking the left-most instead let a client
            # forge its own address and slip every per-IP limit.
            entries = [part.strip() for part in forwarded.split(",") if part.strip()]
            if len(entries) >= config.TRUSTED_PROXY_COUNT:
                return entries[-config.TRUSTED_PROXY_COUNT][:64]
            # Fewer hops than configured means the request did not pass through
            # the expected proxies. Trust the socket peer rather than a value
            # the chain cannot vouch for.
    return (request.client.host if request.client else "")[:64]


def request_context(request: Request) -> RequestContext:
    return RequestContext(
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:400],
    )


# ------------------------------------------------------------------- cookies


def set_session_cookies(
    response: Response, *, session_secret: str, csrf_secret: str
) -> None:
    """Give the browser both halves of a session.

    The session cookie is HttpOnly: script on the page has no reason to read it
    and every reason not to be able to. The CSRF cookie is deliberately not,
    because the page has to read it to put it in a header.
    """
    common = {
        "secure": config.COOKIE_SECURE,
        "samesite": config.COOKIE_SAMESITE,
        "path": "/",
        # A session cookie with no Max-Age dies with the browser process, which
        # is not what "stays logged in" means. The server decides the real
        # lifetime; this only stops the cookie outliving it.
        "max_age": config.SESSION_ABSOLUTE_HOURS * 3600,
    }
    if config.COOKIE_DOMAIN:
        common["domain"] = config.COOKIE_DOMAIN

    response.set_cookie(
        config.COOKIE_NAME, session_secret, httponly=True, **common
    )
    response.set_cookie(
        config.CSRF_COOKIE_NAME, csrf_secret, httponly=False, **common
    )


def clear_session_cookies(response: Response) -> None:
    """Remove both cookies. Must mirror set_session_cookies exactly.

    A delete_cookie whose path or domain differs from the one that set it does
    nothing at all, and the symptom is a person who cannot sign out.
    """
    for name in (config.COOKIE_NAME, config.CSRF_COOKIE_NAME):
        response.delete_cookie(
            name,
            path="/",
            domain=config.COOKIE_DOMAIN or None,
            secure=config.COOKIE_SECURE,
            samesite=config.COOKIE_SAMESITE,
        )


# ---------------------------------------------------------------- resolution


async def optional_user(request: Request) -> Authenticated | None:
    """Resolve the session cookie if there is one. Never refuses.

    For endpoints that behave differently when signed in but do not require it.
    Runs in a thread because it touches the database, and a synchronous query on
    the event loop stalls every streaming answer in flight.
    """
    secret = request.cookies.get(config.COOKIE_NAME, "")
    if not secret:
        return None

    try:
        return await asyncio.to_thread(get_service().resolve, secret)
    except Exception:
        # The database is unreachable. Treating that as "signed out" would hand
        # anonymous access to endpoints that are supposed to be gated, so it is
        # an error, not an absence.
        log.exception("Could not resolve session")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "auth_unavailable", "message": "Sign-in is unavailable."},
        ) from None


async def current_user(request: Request) -> Authenticated:
    """Require a signed-in person, and a CSRF token on anything that changes.

    This is the gate. Endpoints depend on it and get an `Authenticated` or a
    401; there is no third outcome and no flag to pass.
    """
    authenticated = await optional_user(request)

    if authenticated is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "not_authenticated",
                "message": "Sign in to continue.",
            },
        )

    if request.method not in SAFE_METHODS:
        _require_csrf(request, authenticated)

    return authenticated


def _require_csrf(request: Request, authenticated: Authenticated) -> None:
    """Double-submit check, compared against the hash held with the session.

    Comparing the header to the cookie alone would accept any pair an attacker
    could set. Comparing the header's hash to the session's stored hash means
    the value has to be the one this server issued for this session.
    """
    submitted = request.headers.get(config.CSRF_HEADER_NAME, "")

    if not submitted or not tokens.constant_time_equals(
        tokens.hash_secret(submitted), authenticated.session.csrf_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "csrf_failed",
                "message": "Your session could not be verified. Reload the page "
                "and try again.",
            },
        )


async def require_admin(
    authenticated: Authenticated = Depends(current_user),
) -> Authenticated:
    """For endpoints only an administrator may call.

    RBAC over documents is P2 and is not built. This is the role claim being
    used for the one thing it is needed for now, which is administration, and
    it is the seam FR-28 will widen later.
    """
    if authenticated.user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "forbidden",
                "message": "You do not have access to this.",
            },
        )
    return authenticated


async def enforced_user(request: Request) -> Authenticated | None:
    """`current_user`, unless this deployment has turned the gate off.

    The escape hatch for AUTH_ENFORCE, in one place. Endpoints that predate
    authentication depend on this instead of `current_user`, so switching the
    gate on and off is a configuration change rather than a code change, and
    /api/health reports which state it is in.
    """
    if not config.ENFORCE:
        return await optional_user(request)
    return await current_user(request)
