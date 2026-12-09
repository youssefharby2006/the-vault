"""Retry the transient failures, surface the real ones.

Three things the pipeline talks to can fail for a moment and succeed a second
later: Tavily, Ollama, and PostgreSQL. Losing a whole document to a dropped
connection is the wrong answer when the next attempt would have worked.

Retrying indiscriminately is also wrong. A 404 from Ollama means the model is
not pulled, and hammering it three times just delays a clear error. Every caller
therefore supplies a predicate saying which failures are worth repeating.

Only operations that are safe to repeat go through here. All three are: the
Tavily extract is a read, the embedding call is pure, and the database write is
an upsert.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 1.0


def with_retries(
    operation: Callable[[], T],
    *,
    description: str,
    should_retry: Callable[[BaseException], bool],
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY,
) -> T:
    """Run `operation`, repeating transient failures with exponential backoff.

    Raises the last exception once the attempts are spent, so a caller that
    treats failure as fatal still sees the real cause.
    """
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except BaseException as err:
            if attempt >= attempts or not should_retry(err):
                raise

            delay = base_delay * (2 ** (attempt - 1))
            log.warning(
                "%s failed (attempt %d/%d), retrying in %.1fs: %s",
                description,
                attempt,
                attempts,
                delay,
                err,
            )
            time.sleep(delay)

    # Unreachable: the loop either returns or raises.
    raise AssertionError("retry loop exited without result")


def is_transient_http(err: BaseException) -> bool:
    """True for network blips and server-side failures, false for bad requests.

    A 429 or 5xx is worth repeating. A 400 or 404 means the request itself is
    wrong (model not pulled, bad payload) and will fail identically next time.
    """
    import requests

    if isinstance(err, (requests.Timeout, requests.ConnectionError)):
        return True

    if isinstance(err, requests.HTTPError):
        response = err.response
        if response is None:
            return True
        return response.status_code == 429 or response.status_code >= 500

    return False


def is_transient_httpx(err: BaseException) -> bool:
    """The httpx equivalent of is_transient_http, for sources on that client.

    Kept separate rather than folded into is_transient_http because that one
    imports requests to do its isinstance checks, and a caller using httpx would
    fall through every branch and get False for a timeout it should have
    retried.
    """
    import httpx

    if isinstance(err, (httpx.TimeoutException, httpx.NetworkError)):
        return True

    if isinstance(err, httpx.HTTPStatusError):
        return err.response.status_code == 429 or err.response.status_code >= 500

    return False


def is_transient_db(err: BaseException) -> bool:
    """True for connection-level database failures.

    OperationalError covers the server being down, restarting, or dropping the
    connection. A constraint violation or a type error is our bug and is not
    retried.
    """
    import psycopg

    return isinstance(err, psycopg.OperationalError)


def is_transient_fetch(err: BaseException) -> bool:
    """True for anything Tavily raises except an obvious client error.

    tavily-python does not expose a typed error hierarchy, so this cannot
    discriminate as precisely as the other two. The extract is a read, so
    repeating it is safe, and the attempt count bounds the cost.
    """
    message = str(err).lower()
    permanent = ("api key", "unauthorized", "forbidden", "invalid")
    return not any(term in message for term in permanent)
