"""One place that decides which client reads the workspace.

`CLICKUP_SOURCE` picks between ClickUp's own API and the read-only Forge
mirror on the tailnet. Both expose the same surface, so every caller below
this line is the same for either source.

It lives in its own module because the choice used to be made in `sync.py`
and nowhere else: `cleanup.py` and the `/attachment` route each built a
`ClickUpClient` directly, so under the gateway (the deployed default) every
check they made went to api.clickup.com with a `vault_...` key and was
refused. The cleanup counted each refusal as an outage, which fails safe but
leaves a deleted task in the index for the life of the deployment, and
`/attachment` could not refresh a named task live.

Importing this module rather than either client keeps the switch to one line
in one file.
"""

from __future__ import annotations

import threading
from typing import Protocol, runtime_checkable

from clickup import config
from clickup.model import Comment, Task


@runtime_checkable
class TaskSource(Protocol):
    """What every caller outside `sync.py` needs from a workspace client.

    Deliberately smaller than either implementation. `sync.py` uses more of
    the surface (listing, attachments, Docs) and holds a concrete client;
    everything else reads one task at a time, and this is the contract it
    depends on.
    """

    def get_task(self, task_id: str) -> Task: ...

    def comments_for(self, task_id: str) -> list[Comment]: ...

    def close(self) -> None: ...


def build_client(*, stop: threading.Event | None = None):
    """Return the client `CLICKUP_SOURCE` names, ready to use.

    The caller owns it and must `close()` it, as both clients hold an open
    HTTP connection pool.
    """
    if config.SOURCE == "gateway":
        # Imported here, not at module scope, so a deployment reading ClickUp
        # directly does not pay for the gateway module and vice versa.
        from clickup.gateway import GatewayClient

        return GatewayClient(stop=stop)

    from clickup.client import ClickUpClient

    return ClickUpClient(stop=stop)


def credentials_present() -> bool:
    """True when this deployment has what the chosen source needs.

    `require_credentials()` raises with the fix named; this answers the same
    question where a missing credential is not fatal, such as the optional
    `/attachment` route.
    """
    try:
        config.require_credentials()
    except RuntimeError:
        return False
    return True
