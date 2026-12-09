"""Response headers that make a browser defend the app for us.

None of this is a substitute for terminating TLS properly. It is the half of
HTTPS that belongs in the application: telling the browser never to come back
over plain HTTP, and closing the browser-side holes that a session cookie makes
worth attacking.

`HSTS` is sent only on responses that already arrived over HTTPS. Sending it
over plain HTTP is meaningless (a browser ignores it) and actively harmful to
debug, because a developer who once loaded the app over https on localhost gets
their browser pinning it forever.
"""

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.types import ASGIApp

from auth import config

# Nothing here loads a third-party script, a font from a CDN or an iframe, and
# the product's whole premise is that nothing leaves the machine. The policy
# says exactly that, so a script injected into a page has nowhere to send what
# it reads.
#
# 'unsafe-inline' for styles is the one concession: the bundler emits inline
# style attributes and removing them would mean a nonce plumbed through the
# build for no security this deployment needs.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        # The API and its SSE stream are same-origin. Anything else is a leak.
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "base-uri 'self'",
        "object-src 'none'",
    ]
)

SECURITY_HEADERS = {
    # Stops a browser guessing that a JSON body is HTML and running it.
    "X-Content-Type-Options": "nosniff",
    # Belt and braces with frame-ancestors above, for anything that predates it.
    "X-Frame-Options": "DENY",
    # No internal path or query travels to a third party in a Referer header.
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds the headers above to every response, and redirects to HTTPS if asked.

    The redirect is off by default: the usual arrangement terminates TLS in
    front of this process, and a second redirect there is at best noise and at
    worst a loop with the one in front.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        if (
            config.REQUIRE_HTTPS
            and not _is_secure(request)
            and "x-forwarded-proto" not in request.headers
        ):
            # Only when nothing in front is terminating TLS. An
            # `X-Forwarded-Proto` header, trusted or not, means a proxy is
            # already deciding http vs https, so redirecting here as well loops
            # forever when the proxy keeps forwarding plain HTTP. Owning the
            # redirect is the proxy's job in that arrangement; this process only
            # forces the upgrade when it is the edge.
            #
            # 307 rather than 301: a POST that arrived over plain HTTP has
            # already leaked its body, but turning it into a GET would also lose
            # it, and the person would see a broken form instead of a retry.
            return RedirectResponse(
                request.url.replace(scheme="https"),
                status_code=307,
            )

        response: Response = await call_next(request)

        for header, value in SECURITY_HEADERS.items():
            # Never overwrite a header a route set deliberately.
            response.headers.setdefault(header, value)

        if _is_secure(request):
            response.headers.setdefault(
                "Strict-Transport-Security",
                f"max-age={config.HSTS_MAX_AGE}; includeSubDomains",
            )

        return response


def _is_secure(request: Request) -> bool:
    """Whether this request reached us over TLS, including through a proxy.

    X-Forwarded-Proto is only meaningful when something the deployment controls
    sets it, which is the same condition AUTH_TRUST_FORWARDED_FOR describes, so
    it reuses that switch rather than inventing a second one.
    """
    if request.url.scheme == "https":
        return True
    if config.TRUST_FORWARDED_FOR:
        return request.headers.get("x-forwarded-proto", "").lower() == "https"
    return False
