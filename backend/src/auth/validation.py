"""The rules a submitted value must satisfy, and nothing else.

This module is the authority. `frontend/src/lib/auth/validation.ts` holds the
same rules so a person gets told about a mistake before a round trip, but the
browser copy is a courtesy and this one is the decision. Anything the browser
lets through is checked again here, because the browser is not a place where
rules are enforced.

The two files name each other in their headers. Change one, change the other,
and the tests in `tests/test_auth_validation.py` pin the cases that matter.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from auth import config

# Deliberately not RFC 5322. That grammar admits addresses no company mail
# system will ever issue, and the cost of admitting them is a class of parsing
# bug. This is the boring subset: a local part of common characters, a dotted
# domain, a two-or-more letter final label.
#
# Length is checked separately so the failure message can say which part was
# too long.
EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
    r"(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}$"
)

EMAIL_MAX_LENGTH = 254
EMAIL_LOCAL_MAX_LENGTH = 64

# A display name, not an identifier. Letters in any script, plus the marks and
# joiners real names use. No control characters, no angle brackets, because this
# value is rendered in a browser and mailed in a header.
NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 80
NAME_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f<>\"\\]")

# Length first, composition second. Length is what actually costs an attacker
# work; the class requirements are here because they are what a person expects
# a password field to ask for, and because they cheaply exclude the worst
# choices.
PASSWORD_MIN_LENGTH = 12
# Not a security limit. Argon2 is happy with far more; this stops a megabyte of
# request body reaching the hasher.
PASSWORD_MAX_LENGTH = 128

PASSWORD_LOWER = re.compile(r"[a-z]")
PASSWORD_UPPER = re.compile(r"[A-Z]")
PASSWORD_DIGIT = re.compile(r"[0-9]")
PASSWORD_SYMBOL = re.compile(r"[^A-Za-z0-9]")

# Passwords that satisfy every rule above and are still the first thing tried.
# A short, honest list beats a large one nobody maintains: the real defence is
# the rate limiter and the lockout.
PASSWORD_BLOCKLIST = frozenset(
    {
        "password1234",
        "passw0rd1234",
        "qwertyuiop12",
        "administrator",
        "letmein12345",
        "welcome12345",
        "changeme1234",
        "iloveyou1234",
        "abcd1234efgh",
        "thevault1234",
    }
)


class ValidationError(ValueError):
    """A submitted value broke a rule. The message is safe to show a person.

    `field` lets the API put the message next to the input that caused it,
    which is the difference between a form that can be corrected and one that
    just says no.
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class NormalisedEmail:
    """An address that passed, split into the pieces the rest of the code wants."""

    address: str
    local_part: str
    domain: str


def normalise_email(raw: object) -> NormalisedEmail:
    """Validate and lower-case an address. Raises ValidationError.

    Lower-casing the whole address, local part included, is a deliberate
    simplification: the standard says the local part may be case sensitive, and
    no mail system a consultancy uses actually treats it that way. Folding it
    means Sam@ and sam@ cannot become two accounts, which is worth more here
    than standards purity.
    """
    if not isinstance(raw, str):
        raise ValidationError("email", "Enter your work email address.")

    address = raw.strip().lower()

    if not address:
        raise ValidationError("email", "Enter your work email address.")

    if len(address) > EMAIL_MAX_LENGTH:
        raise ValidationError("email", "That email address is too long.")

    if not EMAIL_PATTERN.fullmatch(address):
        raise ValidationError("email", "That does not look like an email address.")

    local_part, _, domain = address.rpartition("@")

    if len(local_part) > EMAIL_LOCAL_MAX_LENGTH:
        raise ValidationError("email", "That email address is too long.")

    return NormalisedEmail(address=address, local_part=local_part, domain=domain)


def require_allowed_domain(email: NormalisedEmail) -> None:
    """Refuse an address outside the company. Raises ValidationError.

    An empty allowlist refuses everything. That is the point: a control that
    lets everyone through when unconfigured is not a control. "*" admits every
    address, because someone wrote it down.
    """
    if config.any_domain_allowed():
        return

    if not config.ALLOWED_EMAIL_DOMAINS:
        raise ValidationError(
            "email",
            "Accounts are not open on this deployment. Ask an administrator to "
            "configure the permitted email domains.",
        )

    if email.domain not in config.ALLOWED_EMAIL_DOMAINS:
        permitted = ", ".join(sorted(config.ALLOWED_EMAIL_DOMAINS))
        raise ValidationError(
            "email",
            f"Use your company email address. Permitted domains: {permitted}.",
        )


def normalise_name(raw: object) -> str:
    """Validate and tidy a display name. Raises ValidationError."""
    if not isinstance(raw, str):
        raise ValidationError("fullName", "Enter your name.")

    # NFC first, so a name typed with combining marks compares and stores the
    # same way as the same name typed with precomposed characters.
    name = unicodedata.normalize("NFC", raw).strip()
    # Any run of whitespace becomes one space. Tabs and newlines pasted from a
    # spreadsheet are the common case.
    name = re.sub(r"\s+", " ", name)

    if len(name) < NAME_MIN_LENGTH:
        raise ValidationError("fullName", "Enter your full name.")

    if len(name) > NAME_MAX_LENGTH:
        raise ValidationError(
            "fullName", f"Keep your name under {NAME_MAX_LENGTH} characters."
        )

    if NAME_FORBIDDEN.search(name):
        raise ValidationError("fullName", "Your name contains characters we cannot store.")

    return name


def check_password(raw: object, *, email: NormalisedEmail | None = None) -> str:
    """Validate a new password. Returns it unchanged. Raises ValidationError.

    Returns rather than transforms: a password is bytes the person typed, and
    normalising it here would mean the same keystrokes stop matching the day
    this function changes.
    """
    if not isinstance(raw, str):
        raise ValidationError("password", "Choose a password.")

    if len(raw) < PASSWORD_MIN_LENGTH:
        raise ValidationError(
            "password",
            f"Use at least {PASSWORD_MIN_LENGTH} characters.",
        )

    if len(raw) > PASSWORD_MAX_LENGTH:
        raise ValidationError(
            "password",
            f"Keep it under {PASSWORD_MAX_LENGTH} characters.",
        )

    if not PASSWORD_LOWER.search(raw):
        raise ValidationError("password", "Include a lower-case letter.")

    if not PASSWORD_UPPER.search(raw):
        raise ValidationError("password", "Include a capital letter.")

    if not PASSWORD_DIGIT.search(raw):
        raise ValidationError("password", "Include a number.")

    folded = raw.strip().lower()

    if folded in PASSWORD_BLOCKLIST:
        raise ValidationError("password", "That password is too easy to guess.")

    # The single most common bad choice, and the one an attacker who knows the
    # company's address format tries first.
    if email is not None and len(email.local_part) >= 4 and email.local_part in folded:
        raise ValidationError("password", "Do not use your email address in your password.")

    return raw


def password_strength(raw: str) -> int:
    """A 0 to 4 score for the meter in the browser. Advisory, never a gate.

    Deliberately crude and deliberately not the thing that decides whether a
    password is accepted. `check_password` decides. This exists so the same
    number is computed the same way on both sides if anything ever needs it
    server-side.
    """
    if len(raw) < PASSWORD_MIN_LENGTH:
        return 0

    score = 1
    if len(raw) >= 16:
        score += 1
    if PASSWORD_SYMBOL.search(raw):
        score += 1
    classes = sum(
        1
        for pattern in (PASSWORD_LOWER, PASSWORD_UPPER, PASSWORD_DIGIT)
        if pattern.search(raw)
    )
    if classes == 3 and len(raw) >= 14:
        score += 1

    return min(score, 4)
