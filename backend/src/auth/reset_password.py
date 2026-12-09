"""Set a new password for somebody who forgot theirs. Run by an administrator.

    python -m auth.reset_password person@meticulosity.ae

There is no email in The Vault, so there is no reset link: a forgotten
password is reset by whoever runs the machine. This is that reset, done with
the application's own code so the password obeys the same rules as signup and
is hashed the same way, rather than an UPDATE somebody writes by hand.

It asks for the password twice without echoing it, never takes it as an
argument (arguments land in shell history and the process list), clears any
lockout, ends every session the account has, and writes an audit line.

The person should change it themselves after signing in with it. That is an
instruction to give them, not something this can enforce.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Callable

from auth import store, validation
from auth.passwords import Argon2Hasher


def reset(
    email: str,
    *,
    ask: Callable[[str], str] = getpass.getpass,
    out: Callable[[str], None] = print,
) -> int:
    """Reset one account's password. Returns a process exit code."""
    try:
        parsed = validation.normalise_email(email)
    except validation.ValidationError as err:
        out(err.message)
        return 2

    user = store.find_by_email(parsed.address)
    if user is None:
        out(f"No account for {parsed.address}.")
        return 1

    password = ask("New password: ")
    try:
        validation.check_password(password, email=parsed)
    except validation.ValidationError as err:
        out(err.message)
        return 2

    if ask("Type it again: ") != password:
        out("The two passwords do not match. Nothing was changed.")
        return 2

    # One transaction: the new hash and the session revocation land together or
    # not at all, so a mid-operation failure can never leave the password
    # changed while the person's old sessions stay valid.
    revoked = store.set_password_and_revoke(user.id, Argon2Hasher().hash(password))
    store.record_event(
        event="password_reset_by_admin",
        user_id=user.id,
        email=user.email,
        detail=f"sessions_revoked={revoked}",
    )

    out(
        f"Password reset for {user.email}. {revoked} session(s) ended. "
        "Ask them to change it after they sign in."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m auth.reset_password",
        description="Set a new password for an account. The password is asked for, never passed.",
    )
    parser.add_argument("email", help="the account's email address")
    args = parser.parse_args(argv)
    return reset(args.email)


if __name__ == "__main__":
    sys.exit(main())
