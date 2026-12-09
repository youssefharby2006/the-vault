"""One conditional HTTP request, and what its answer means.

The whole point of the sweep is to spend as little as possible on documents that
have not changed, and a conditional request is how: send back the validators the
server gave us last time, and a server that agrees answers 304 with no body.
Two thousand unchanged pages then cost two thousand empty responses rather than
two thousand downloads and two thousand re-embeds.

FR-23 is explicit that headers are a hint and not proof. So a 200 is not treated
as "this changed" either: the body is hashed and compared, and a server that
sends a fresh Last-Modified for an identical page is caught there rather than
costing a re-embed. Every published caching header is advisory in practice; the
hash is the only thing that actually settles it.

httpx is already a dependency and already used by scrape.py, whose retry policy
this reuses.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

import httpx

from ingestion_pipeline.document import content_hash, normalise_for_digest  # noqa: F401
from ingestion_pipeline.retry import with_retries
from ingestion_pipeline.scrape import (
    MAX_REDIRECTS,
    REDIRECT_STATUSES,
    RedirectRefused,
    is_public_host,
    is_web_url,
    same_site_hop,
)
from urllib.parse import urljoin, urlparse
from refresh import config

log = logging.getLogger(__name__)

# Same shape scrape.py sends. A source that blocks unknown agents blocks the
# refresh too, and then the corpus silently stops being maintained.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class Outcome(Enum):
    """What the server said, in terms the sweep acts on."""

    UNCHANGED = "unchanged"
    CHANGED = "changed"
    MISSING = "missing"
    FAILED = "failed"


@dataclass(frozen=True)
class FetchResult:
    outcome: Outcome
    html: str = ""
    etag: str = ""
    last_modified: str = ""
    status_code: int = 0
    detail: str = ""


def content_digest(text: str) -> str:
    """The hash the sweep compares against.

    Over the extracted text rather than the raw HTML, because a page whose only
    change is a rotating banner, a build id in a comment or a CSRF token in a
    form has not changed in any way a reader or a retrieval index cares about.
    Hashing the HTML would re-embed the whole corpus every week.

    Delegates to the ingestion pipeline's hash rather than defining a second
    one. The sweep and the pipeline that first indexed a page must agree on
    whether it changed, and two functions that only happened to agree is how
    they stopped agreeing.
    """
    return content_hash(text)


def conditional_get(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    timeout: float | None = None,
    external: bool = False,
) -> FetchResult:
    """Ask for `url`, telling the server what we already have.

    Never raises. Every failure becomes an outcome the caller can act on,
    because one unreachable page must not end a sweep over two thousand.
    """
    headers = dict(HEADERS)
    # Echoed exactly as they were received. An ETag is an opaque token and
    # reformatting an HTTP date is a good way to make a server stop agreeing.
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    timeout = timeout or config.REQUEST_TIMEOUT_SECONDS

    # `external` is a page a web search surfaced, held to the ingestion
    # pipeline's rules: a public address, and every redirect followed by hand,
    # checked before it is requested. Otherwise a stored page that later
    # redirected elsewhere would be re-indexed with another site's text under
    # its own address, or send the sweep to an internal one. A refusal is
    # FAILED, never MISSING: it is not evidence the page is gone. The knowledge
    # base keeps httpx's own redirects, because its pages move between
    # HubSpot hosts on purpose.
    if external and not (is_web_url(url) and is_public_host(urlparse(url).hostname)):
        return FetchResult(outcome=Outcome.FAILED, detail="not a public web address")

    def get() -> httpx.Response:
        if not external:
            return httpx.get(
                url, headers=headers, timeout=timeout, follow_redirects=True
            )
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            response = httpx.get(
                current, headers=headers, timeout=timeout, follow_redirects=False
            )
            location = (
                response.headers.get("location")
                if response.status_code in REDIRECT_STATUSES
                else None
            )
            if not location:
                return response
            target = urljoin(current, location)
            if not same_site_hop(url, target):
                raise RedirectRefused("redirected to another site")
            current = target
        raise RedirectRefused("too many redirects")

    try:
        response = with_retries(
            get,
            description=f"refresh fetch {url}",
            should_retry=_is_transient,
        )
    except Exception as exc:
        # An outage, not a deletion. FR-25: this must never look like evidence
        # that a page is gone.
        log.warning("refresh fetch failed for %s: %s", url, exc)
        return FetchResult(outcome=Outcome.FAILED, detail=str(exc)[:200])

    status = response.status_code

    if status == 304:
        return FetchResult(outcome=Outcome.UNCHANGED, status_code=status)

    if status in (404, 410):
        # Evidence, not proof. The caller counts it and waits for the policy in
        # config to be satisfied before anything is removed.
        return FetchResult(outcome=Outcome.MISSING, status_code=status)

    if status >= 400:
        return FetchResult(
            outcome=Outcome.FAILED,
            status_code=status,
            detail=f"HTTP {status}",
        )

    if not response.text.strip():
        # A 200 with nothing in it. Treating that as a change would replace a
        # real document with an empty one, which is worse than doing nothing.
        return FetchResult(
            outcome=Outcome.FAILED,
            status_code=status,
            detail="empty body",
        )

    return FetchResult(
        outcome=Outcome.CHANGED,
        html=response.text,
        etag=response.headers.get("ETag", ""),
        last_modified=response.headers.get("Last-Modified", ""),
        status_code=status,
    )


def _is_transient(error: BaseException) -> bool:
    """Worth trying again: a timeout, a dropped connection, a 5xx."""
    if isinstance(error, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code >= 500
    return False
