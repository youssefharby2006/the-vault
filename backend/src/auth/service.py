"""What signup, login, logout and changing a password actually mean.

This is the policy layer. It knows nothing about HTTP: no request, no response,
no cookie, no status code. It takes values, applies rules, talks to the store,
and returns results or raises. That is what makes it testable without a server
and what keeps the router free of decisions.

Three rules run through the whole file and are worth stating once:

  1. **Never confirm whether an address has an account.** Signup and login
     answer the same way for an address that exists and one that does not. An
     endpoint that distinguishes them is an endpoint that enumerates the
     company's staff list.
  2. **Every failure costs the same time.** A wrong password and an unknown
     address both run a full Argon2 verify, so the difference is not readable
     from a stopwatch.
  3. **Changing a password ends every session.** A change that leaves the
     attacker's browser signed in has changed a credential and nothing else.

There is no email. Accounts are usable the moment they are created, and a
forgotten password is reset by an administrator in the database rather than
through a link. That is a deliberate trade: sending mail as the company meant
holding a credential for somebody's mailbox, and this product is not worth one.
A consultant who forgets their password asks somebody, which for a team this
size is cheaper than the machinery it replaces.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from auth import config, rate_limit, store, tokens, validation
from auth.model import Authenticated, Session, User
from auth.passwords import PasswordHasher, default_hasher
from auth.validation import ValidationError

log = logging.getLogger(__name__)


class AuthError(Exception):
    """A request that cannot be granted, phrased for the person who made it.

    `code` is for the browser to branch on, `message` is for a person to read,
    and `field` puts the message next to an input when one is at fault.
    """

    status_code = 400

    def __init__(self, code: str, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


class InvalidCredentials(AuthError):
    status_code = 401

    def __init__(self) -> None:
        # One message for every way a sign-in can fail on identity. See rule 1.
        super().__init__(
            "invalid_credentials",
            "That email and password do not match an account.",
        )


class AccountLocked(AuthError):
    status_code = 423

    def __init__(self, minutes: int) -> None:
        super().__init__(
            "account_locked",
            f"Too many failed attempts. Try again in {minutes} minutes, or "
            "reset your password.",
        )


class AccountDisabled(AuthError):
    status_code = 403

    def __init__(self) -> None:
        super().__init__(
            "account_disabled",
            "This account has been disabled. Contact an administrator.",
        )


@dataclass(frozen=True)
class SignupResult:
    # None only when the address already had an account.
    user: User | None
    # False when the address already had an account.
    created: bool
    # The session opened for a newly created account, so signing up puts the
    # person straight into the product instead of at a screen with nothing on
    # it. None for a duplicate, which cannot be signed in: we do not know that
    # whoever submitted the form owns that address.
    login: "LoginResult | None" = None


@dataclass(frozen=True)
class LoginResult:
    user: User
    session: Session
    # The two secrets the browser is given. This is the only place they exist
    # in the clear, and they are never logged, stored or returned again.
    session_secret: str
    csrf_secret: str


@dataclass(frozen=True)
class RequestContext:
    """Who is asking, as far as the server can tell.

    Both fields are advisory. `ip` is what the rate limiter counts against and
    what the audit trail records; it is only as trustworthy as the deployment's
    proxy configuration, which is why AUTH_TRUST_FORWARDED_FOR defaults to off.
    """

    ip: str = ""
    user_agent: str = ""


class AuthService:
    """The operations, with their dependencies handed in rather than imported.

    Constructor injection so a test can pass a hasher that does no work, and so
    replacing it in production is a wiring change (NFR-4).
    """

    def __init__(self, *, hasher: PasswordHasher | None = None) -> None:
        self._hasher = hasher or default_hasher

    # ---------------------------------------------------------------- signup

    def sign_up(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        context: RequestContext,
    ) -> SignupResult:
        """Create an account, usable immediately.

        Raises ValidationError for a value the person can fix, RateLimited when
        the client has had enough goes, and nothing at all for an address that
        already exists: that case returns `created=False` and the router answers
        as though it worked, so submitting a colleague's address tells you
        nothing about whether they have an account.
        """
        rate_limit.check(rate_limit.SIGNUP_PER_IP, context.ip)

        parsed = validation.normalise_email(email)
        validation.require_allowed_domain(parsed)
        name = validation.normalise_name(full_name)
        validation.check_password(password, email=parsed)

        # Whether the first account becomes an administrator is policy and lives
        # here. Whether *this* account is the first one is a question only the
        # database can answer safely, so it is asked inside the insert's own
        # transaction rather than out here where the answer would be stale by
        # the time the row is written.
        try:
            user = store.create_user(
                email=parsed.address,
                email_domain=parsed.domain,
                full_name=name,
                password_hash=self._hasher.hash(password),
                role="employee",
                promote_if_first=config.BOOTSTRAP_FIRST_USER_AS_ADMIN,
            )
        except store.EmailAlreadyRegistered:
            store.record_event(
                event="signup_duplicate",
                email=parsed.address,
                ip=context.ip,
                user_agent=context.user_agent,
            )
            # Answering "that address is taken" is a deliberate trade, made
            # when signup started opening a session. The two cannot both hold:
            # signing somebody in requires the account to be theirs, so a
            # duplicate has to be refused out loud. What it costs is that the
            # form can be used to test whether a colleague has an account. On a
            # LAN-only tool whose signups are already restricted to one company
            # domain, the staff list it could reveal is one every employee
            # already has.
            # Deliberately not the existing account. The router only needs to
            # know a row was not written, and fetching the user here would put
            # somebody else's name and role one router change away from being
            # handed to whoever guessed their address.
            return SignupResult(user=None, created=False)

        store.record_event(
            event="signup",
            user_id=user.id,
            email=user.email,
            ip=context.ip,
            user_agent=context.user_agent,
            detail=f"role={user.role}",
        )
        log.info("Account created for %s with role %s", user.email, user.role)

        # Straight in. The password was just typed, correctly, twice, which is
        # the same proof `log_in` asks for, so making them type it again would
        # be ceremony rather than a check.
        return SignupResult(
            user=user, created=True, login=self._open_session(user, context)
        )

    # ----------------------------------------------------------------- login

    def log_in(
        self,
        *,
        email: str,
        password: str,
        context: RequestContext,
    ) -> LoginResult:
        """Check a password and open a session.

        The order of checks matters. Rate limits come first so a locked-out
        client cannot use this endpoint to probe anything. The password is
        verified before the account's state is examined, so "this account is
        disabled" is only ever said to someone who proved they own it.
        """
        rate_limit.check(rate_limit.LOGIN_PER_IP, context.ip)

        try:
            parsed = validation.normalise_email(email)
        except ValidationError:
            # A malformed address cannot match an account, and saying "that is
            # not an email" here would distinguish it from one that simply has
            # no account. Spend the time and give the same answer.
            self._hasher.dummy_verify()
            raise InvalidCredentials() from None

        rate_limit.check(rate_limit.LOGIN_PER_EMAIL, parsed.address)

        user = store.find_by_email_with_hash(parsed.address)

        if user is None or user.password_hash is None:
            # Rule 2. Without this, an unknown address answers in a millisecond
            # and a known one in fifty.
            self._hasher.dummy_verify()
            store.record_event(
                event="login_unknown_email",
                email=parsed.address,
                ip=context.ip,
                user_agent=context.user_agent,
            )
            raise InvalidCredentials()

        if user.locked_until is not None and user.locked_until > store.now():
            self._hasher.dummy_verify()
            remaining = max(
                1, int((user.locked_until - store.now()).total_seconds() // 60) + 1
            )
            store.record_event(
                event="login_locked",
                user_id=user.id,
                email=user.email,
                ip=context.ip,
                user_agent=context.user_agent,
            )
            raise AccountLocked(remaining)

        if not self._hasher.verify(user.password_hash, password):
            store.record_login_failure(
                user.id,
                threshold=config.LOCKOUT_THRESHOLD,
                lock_minutes=config.LOCKOUT_MINUTES,
            )
            store.record_event(
                event="login_failed",
                user_id=user.id,
                email=user.email,
                ip=context.ip,
                user_agent=context.user_agent,
            )
            raise InvalidCredentials()

        # From here the caller has proved who they are, so the remaining
        # refusals can be specific without telling an attacker anything.
        if not user.is_active:
            store.record_event(
                event="login_disabled",
                user_id=user.id,
                email=user.email,
                ip=context.ip,
            )
            raise AccountDisabled()

        # Parameters may have been raised since this hash was made. The one
        # moment the password is in hand is the only moment it can be upgraded.
        if self._hasher.needs_rehash(user.password_hash):
            store.set_password(user.id, self._hasher.hash(password))
            log.info("Rehashed password for %s at current parameters", user.email)

        result = self._open_session(user, context)

        store.record_login_success(user.id)
        rate_limit.clear(rate_limit.LOGIN_PER_EMAIL, parsed.address)
        store.record_event(
            event="login",
            user_id=user.id,
            email=user.email,
            ip=context.ip,
            user_agent=context.user_agent,
        )
        return result

    def _open_session(self, user: User, context: RequestContext) -> LoginResult:
        session_secret = tokens.new_secret()
        csrf_secret = tokens.new_secret()

        session = store.create_session(
            user_id=user.id,
            token_hash=tokens.hash_secret(session_secret),
            csrf_hash=tokens.hash_secret(csrf_secret),
            idle_minutes=config.SESSION_IDLE_MINUTES,
            absolute_hours=config.SESSION_ABSOLUTE_HOURS,
            user_agent=context.user_agent,
            ip=context.ip,
        )

        # Oldest first, so a shared machine or a scripted loop cannot grow the
        # table without bound. Done after the insert so the new session is one
        # of the ones kept.
        store.trim_sessions(user.id, keep=config.MAX_SESSIONS_PER_USER)

        return LoginResult(
            user=user,
            session=session,
            session_secret=session_secret,
            csrf_secret=csrf_secret,
        )

    # -------------------------------------------------------------- sessions

    def resolve(self, session_secret: str) -> Authenticated | None:
        """Turn a cookie into an account, or None. Runs on every request.

        Extends the idle expiry as a side effect, which is what "stays logged
        in" means: a person working through an afternoon is not signed out
        because twelve hours passed since they typed their password.
        """
        if not session_secret:
            return None

        found = store.load_session(tokens.hash_secret(session_secret))
        if found is None:
            return None

        user, session = found

        # A session opened before the account was disabled must stop working the
        # moment it is disabled, not when it expires.
        if not user.is_active:
            store.revoke_session(session.id)
            return None

        store.touch_session(session.id, idle_minutes=config.SESSION_IDLE_MINUTES)
        return Authenticated(user=user, session=session)

    def log_out(self, authenticated: Authenticated, context: RequestContext) -> None:
        """End one session. The other browsers this person uses are untouched."""
        store.revoke_session(authenticated.session.id)
        store.record_event(
            event="logout",
            user_id=authenticated.user.id,
            email=authenticated.user.email,
            ip=context.ip,
            user_agent=context.user_agent,
        )

    def log_out_everywhere(
        self, authenticated: Authenticated, context: RequestContext
    ) -> int:
        """End every session for this account, this one included."""
        count = store.revoke_all_sessions(authenticated.user.id)
        store.record_event(
            event="logout_all",
            user_id=authenticated.user.id,
            email=authenticated.user.email,
            ip=context.ip,
            detail=f"sessions={count}",
        )
        return count

    # ------------------------------------------------------ password change

    def change_password(
        self,
        *,
        authenticated: Authenticated,
        current_password: str,
        new_password: str,
        context: RequestContext,
    ) -> None:
        """Change a password from inside a session. Requires the current one.

        Asking for the current password is what stops an unattended browser from
        becoming a permanent account takeover.

        Rate limited on both axes first, exactly as login is. This endpoint
        verifies a password, so without a ceiling a stolen session cookie was
        an unlimited oracle for the password behind it, and every guess bought
        a full Argon2 verify on a machine with four cores.
        """
        rate_limit.check(rate_limit.PASSWORD_CHANGE_PER_IP, context.ip)
        rate_limit.check(
            rate_limit.PASSWORD_CHANGE_PER_ACCOUNT, authenticated.user.email
        )

        user = store.find_by_email_with_hash(authenticated.user.email)
        if user is None or user.password_hash is None:
            raise InvalidCredentials()

        if not self._hasher.verify(user.password_hash, current_password):
            store.record_event(
                event="password_change_failed",
                user_id=user.id,
                email=user.email,
                ip=context.ip,
            )
            raise AuthError(
                "invalid_credentials",
                "That is not your current password.",
                field="currentPassword",
            )

        parsed = validation.normalise_email(user.email)
        validation.check_password(new_password, email=parsed)

        if self._hasher.verify(user.password_hash, new_password):
            raise AuthError(
                "password_unchanged",
                "Choose a password you have not used here before.",
                field="newPassword",
            )

        # One transaction: the new hash and the session revocation land together
        # or not at all. Every other browser goes, but not this one: the person
        # is standing here and signing them out of the tab they just used would
        # be theatre.
        revoked = store.set_password_and_revoke(
            user.id,
            self._hasher.hash(new_password),
            except_session_id=authenticated.session.id,
        )

        store.record_event(
            event="password_changed",
            user_id=user.id,
            email=user.email,
            ip=context.ip,
            detail=f"sessions_revoked={revoked}",
        )

        # Cleared only on success, like login's. A failed attempt that cleared
        # its own counter is a rate limiter that does nothing.
        rate_limit.clear(rate_limit.PASSWORD_CHANGE_PER_ACCOUNT, user.email)



# One instance for the application, built on first use so importing this module
# costs nothing to a caller that only wants the validation helpers.
_service: AuthService | None = None


def get_service() -> AuthService:
    global _service
    if _service is None:
        _service = AuthService()
    return _service


def set_service(service: AuthService | None) -> None:
    """Replace the shared instance. For tests and for wiring at startup."""
    global _service
    _service = service
