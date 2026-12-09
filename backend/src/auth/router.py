"""HTTP shapes for authentication. No policy, no SQL.

Every endpoint here does the same four things: read a body, hand it to the
service in a worker thread, translate the outcome into a status code, and set or
clear cookies. Decisions live in service.py; this file only knows how to say
them over HTTP.

Why a thread for every call: Argon2 is tens of milliseconds of deliberate CPU
work and psycopg is synchronous. Either on the event loop stalls every answer
streaming out of /api/ask at that moment.

Response bodies are deliberately thin. `{"ok": true}` for anything that must not
reveal whether an address exists, the user object for anything the caller has
already proved they may see.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth import config, deps
from auth.model import Authenticated
from auth.rate_limit import RateLimited
from auth.service import AuthError, RequestContext, get_service
from auth.validation import (
    NAME_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    ValidationError,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Pydantic caps the size of what reaches the validator, which is the difference
# between rejecting a 10 MB password and hashing one. The real rules are in
# validation.py; these bounds only stop absurd input earlier.
_EMAIL = Field(min_length=3, max_length=254)
_PASSWORD = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH * 2)
_NAME = Field(min_length=1, max_length=NAME_MAX_LENGTH * 2)


class SignupBody(BaseModel):
    email: str = _EMAIL
    password: str = _PASSWORD
    fullName: str = _NAME


class LoginBody(BaseModel):
    email: str = _EMAIL
    password: str = _PASSWORD


class ChangePasswordBody(BaseModel):
    currentPassword: str = _PASSWORD
    newPassword: str = _PASSWORD


# ------------------------------------------------------------------ helpers


def _error(
    status_code: int,
    code: str,
    message: str,
    *,
    field: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """One error shape for the whole API, so the client has one thing to parse.

    `field` is what lets the browser put the message under the input that caused
    it rather than in a banner at the top of the form.
    """
    body: dict[str, object] = {"code": code, "message": message}
    if field:
        body["field"] = field
    return JSONResponse({"error": body}, status_code=status_code, headers=headers)


def _rate_limited(exc: RateLimited) -> JSONResponse:
    minutes = max(1, exc.retry_after_seconds // 60)
    return _error(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "rate_limited",
        f"Too many attempts. Try again in {minutes} minutes.",
        headers={"Retry-After": str(exc.retry_after_seconds)},
    )


def _unavailable() -> JSONResponse:
    """What an unexpected failure looks like from outside.

    Deliberately says nothing. The stack trace is in the log where an operator
    can read it; the browser gets a sentence, because an exception message here
    can carry a DSN, a relay hostname or a column name.
    """
    return _error(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "auth_unavailable",
        "Sign-in is unavailable right now. Try again shortly.",
    )


# ------------------------------------------------------------------- signup


@router.post("/signup")
async def signup(
    body: SignupBody,
    context: RequestContext = Depends(deps.request_context),
) -> Response:
    """Create an account and sign it in, in one round trip.

    Refuses an address that already has one, rather than answering ambiguously.
    Those cannot both hold: opening a session means the account is the caller's,
    and a duplicate is not demonstrably theirs. AuthService.sign_up records what
    that trades away.
    """
    try:
        result = await asyncio.to_thread(
            get_service().sign_up,
            email=body.email,
            password=body.password,
            full_name=body.fullName,
            context=context,
        )
    except ValidationError as exc:
        return _error(
            status.HTTP_400_BAD_REQUEST, "invalid_input", exc.message, field=exc.field
        )
    except RateLimited as exc:
        return _rate_limited(exc)
    except Exception:
        log.exception("Signup failed")
        return _unavailable()

    if not result.created or result.login is None:
        # Cannot sign somebody in to an account that is not demonstrably
        # theirs, so this is refused rather than answered ambiguously. See
        # AuthService.sign_up for what that trades away and why.
        return _error(
            status.HTTP_409_CONFLICT,
            "already_registered",
            "That address already has an account. Sign in instead.",
            field="email",
        )

    response = JSONResponse(
        {
            "user": result.user.public(),
            "session": {"expiresAt": result.login.session.expires_at.isoformat()},
        },
        status_code=status.HTTP_201_CREATED,
    )
    deps.set_session_cookies(
        response,
        session_secret=result.login.session_secret,
        csrf_secret=result.login.csrf_secret,
    )
    return response


# -------------------------------------------------------------------- login


@router.post("/login")
async def login(
    body: LoginBody,
    context: RequestContext = Depends(deps.request_context),
) -> Response:
    try:
        result = await asyncio.to_thread(
            get_service().log_in,
            email=body.email,
            password=body.password,
            context=context,
        )
    except AuthError as exc:
        return _error(exc.status_code, exc.code, exc.message, field=exc.field)
    except RateLimited as exc:
        return _rate_limited(exc)
    except Exception:
        log.exception("Login failed")
        return _unavailable()

    response = JSONResponse(
        {
            "user": result.user.public(),
            "session": {"expiresAt": result.session.expires_at.isoformat()},
        }
    )
    deps.set_session_cookies(
        response,
        session_secret=result.session_secret,
        csrf_secret=result.csrf_secret,
    )
    return response


@router.post("/logout")
async def logout(
    request: Request,
    context: RequestContext = Depends(deps.request_context),
) -> Response:
    """End this session.

    Resolved by hand rather than through `current_user` because signing out must
    work even when the session has already expired or the CSRF cookie is gone.
    Refusing to sign someone out is a worse outcome than signing out a session
    that was already dead: the cookies are cleared either way.
    """
    authenticated = None
    try:
        authenticated = await deps.optional_user(request)
        if authenticated is not None:
            await asyncio.to_thread(get_service().log_out, authenticated, context)
    except Exception:
        log.warning("Logout could not revoke the session server-side", exc_info=True)

    response = JSONResponse({"ok": True})
    deps.clear_session_cookies(response)
    return response


@router.post("/logout-all")
async def logout_all(
    authenticated: Authenticated = Depends(deps.current_user),
    context: RequestContext = Depends(deps.request_context),
) -> Response:
    """End every session for this account. For a lost or stolen device."""
    try:
        count = await asyncio.to_thread(
            get_service().log_out_everywhere, authenticated, context
        )
    except Exception:
        log.exception("Could not revoke sessions")
        return _unavailable()

    response = JSONResponse({"ok": True, "sessionsEnded": count})
    deps.clear_session_cookies(response)
    return response


# --------------------------------------------------------------- who am i


@router.get("/me")
async def me(request: Request) -> Response:
    """Who is signed in, if anyone.

    200 with a user or 200 with null, never a 401. The browser calls this on
    every load to decide which screen to show, and a 401 for the ordinary case
    of "not signed in yet" would be noise in the console and in the logs.
    """
    try:
        authenticated = await deps.optional_user(request)
    except Exception:
        log.exception("Could not resolve the current session")
        return _unavailable()

    if authenticated is None:
        return JSONResponse({"user": None, "csrfToken": None})

    return JSONResponse(
        {
            "user": authenticated.user.public(),
            "session": {"expiresAt": authenticated.session.expires_at.isoformat()},
            # Echoed so a page reloaded after a restart can rebuild its header
            # without a fresh login. It is not a secret from the page: the page
            # can already read the cookie it came from.
            "csrfToken": request.cookies.get(config.CSRF_COOKIE_NAME),
        }
    )


# ------------------------------------------------------------ password change


@router.post("/change-password")
async def change_password(
    body: ChangePasswordBody,
    authenticated: Authenticated = Depends(deps.current_user),
    context: RequestContext = Depends(deps.request_context),
) -> Response:
    try:
        await asyncio.to_thread(
            get_service().change_password,
            authenticated=authenticated,
            current_password=body.currentPassword,
            new_password=body.newPassword,
            context=context,
        )
    except RateLimited as exc:
        return _rate_limited(exc)
    except ValidationError as exc:
        return _error(
            status.HTTP_400_BAD_REQUEST,
            "invalid_input",
            exc.message,
            field=exc.field or "newPassword",
        )
    except AuthError as exc:
        return _error(exc.status_code, exc.code, exc.message, field=exc.field)
    except Exception:
        log.exception("Password change failed")
        return _unavailable()

    return JSONResponse({"ok": True, "message": "Your password has been changed."})


# ------------------------------------------------------------------- policy


@router.get("/policy")
async def policy() -> Response:
    """The rules the sign-up form should enforce before submitting.

    Served rather than hard-coded in the bundle so that a deployment which
    changes its permitted domains does not need a front-end rebuild, and so the
    form can say which domains those are instead of just refusing.

    The browser copy of the password rules stays in the bundle: it has to run on
    every keystroke, and a network round trip per character is not that.
    """
    return JSONResponse(
        {
            "allowedEmailDomains": sorted(config.ALLOWED_EMAIL_DOMAINS),
            "signupOpen": config.signup_open(),
            "passwordMinLength": PASSWORD_MIN_LENGTH,
            "passwordMaxLength": PASSWORD_MAX_LENGTH,
        }
    )
