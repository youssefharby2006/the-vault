"""What an account and a session are, as data.

Typed rather than dicts, for the reason every other model in this repo is:
a field that gets renamed should break at the boundary, not three layers later
when something renders None.

Nothing here holds a password or a token. The hash of one, yes; the secret
itself never reaches this layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Role = Literal["employee", "admin"]
UserStatus = Literal["active", "disabled"]


@dataclass(frozen=True)
class User:
    id: str
    email: str
    email_domain: str
    full_name: str
    role: Role
    status: UserStatus
    created_at: datetime
    last_login_at: datetime | None = None
    failed_logins: int = 0
    locked_until: datetime | None = None
    # Present only when a caller asked for it, because most callers have no
    # business holding it. `store.find_by_email_with_hash` is the one that does.
    password_hash: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    def public(self) -> dict:
        """The shape the browser is given. No hash, no lockout state.

        Lockout counters are withheld deliberately: they are an operator's
        signal, and echoing them back to whoever is holding the session tells an
        attacker how close they are to the threshold.
        """
        return {
            "id": self.id,
            "email": self.email,
            "name": self.full_name,
            "role": self.role,
            "createdAt": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class Session:
    id: str
    user_id: str
    issued_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime
    csrf_hash: str


@dataclass(frozen=True)
class Authenticated:
    """A resolved session and the account behind it.

    The pair, not either alone: every consumer that wants the user also wants
    to know which session it arrived on, so revoking is possible without a
    second lookup.
    """

    user: User
    session: Session
