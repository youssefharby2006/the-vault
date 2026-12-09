"""Refuse writes that a browser sends to the API on behalf of another site.

Every POST here is expensive: /api/ask and /api/review spend Claude calls and
web searches. Tailnet membership is the only gate in the MVP, so without this
any page an employee happens to open could make their browser post questions
to the Vault. A `text/plain` POST needs no CORS preflight, and `/api/ask` reads
the body as JSON whatever its content type, so dropping CORS alone would not
stop the run; it would only hide the answer from the attacker.

The rule, for every method that is not GET, HEAD or OPTIONS:

1. An Origin listed in CORS_ALLOWED_ORIGINS is accepted.
2. Otherwise, when the browser sent Sec-Fetch-Site, only `same-origin` and
   `none` (typed or bookmarked, not scripted) are accepted. Pages cannot set
   that header, so it cannot be forged from script.
3. Otherwise, for an older browser, an Origin must name this host.
4. A request with neither header is not from a browser (curl, the Slack app,
   the health monitor) and is accepted. Those already run on the VM or reach
   it through the tailnet, which is the boundary this does not replace.

Pure ASGI rather than BaseHTTPMiddleware, which buffers streamed responses and
interferes with the disconnect detection /api/ask relies on to stop a run.
"""

import logging
import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger("uvicorn.error")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ACCEPTED_FETCH_SITES = frozenset({"same-origin", "none"})


def allowed_origins_from_env() -> frozenset[str]:
    """Origins allowed to call the API cross-origin. Empty by default.

    The UI is served from the API's own origin, so nothing needs listing. A UI
    hosted elsewhere (a Vercel preview, say) is named here, comma-separated,
    exactly as the browser sends it: scheme, host and any port.
    """
    raw = os.environ.get("CORS_ALLOWED_ORIGINS", "")
    return frozenset(
        origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()
    )


def _netloc(url: str) -> str:
    try:
        return urlsplit(url).netloc.lower()
    except ValueError:
        return ""


def is_cross_site(
    method: str, headers: Headers, allowed_origins: frozenset[str]
) -> bool:
    """True when a browser sent this write from a page on another site."""
    if method.upper() in SAFE_METHODS:
        return False

    origin = headers.get("origin")
    if origin is not None and origin.rstrip("/") in allowed_origins:
        return False

    fetch_site = headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.lower() not in ACCEPTED_FETCH_SITES

    if origin is None:
        return False

    # `Origin: null` (a sandboxed frame, a file:// page) has no host and so
    # matches nothing. Tailscale Serve keeps the browser's Host and also sends
    # X-Forwarded-Host, and uvicorn listens on loopback only, so both headers
    # come from Serve or from the machine itself.
    request_hosts = {
        host.strip().lower()
        for name in ("host", "x-forwarded-host")
        for host in headers.get(name, "").split(",")
        if host.strip()
    }
    origin_host = _netloc(origin)
    return not origin_host or origin_host not in request_hosts


class CrossSiteRequestGuard:
    """ASGI middleware applying `is_cross_site` before any route runs."""

    def __init__(
        self, app: ASGIApp, allowed_origins: frozenset[str] = frozenset()
    ) -> None:
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if is_cross_site(scope["method"], headers, self.allowed_origins):
                # The origin and path only. Never the body: it is the question.
                logger.warning(
                    "Refused cross-site %s %s origin=%s fetch_site=%s",
                    scope["method"],
                    scope.get("path", ""),
                    headers.get("origin", "-"),
                    headers.get("sec-fetch-site", "-"),
                )
                response = JSONResponse(
                    {
                        "error": {
                            "message": "Cross-site requests are not accepted.",
                            "code": "cross_site_request",
                        }
                    },
                    status_code=403,
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)
