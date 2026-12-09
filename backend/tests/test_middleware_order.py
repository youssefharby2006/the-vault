"""Security headers are on every response, including the refusals.

Starlette's `add_middleware` inserts at the front of the stack, so the last
call is the outermost layer. api.py registered `SecurityHeadersMiddleware`
first and the comment above it said "outermost", which made it the innermost
of the three: the cross-site guard's 403s and CORS's preflight replies never
passed through it and went out with no `Content-Security-Policy`,
`X-Frame-Options` or `X-Content-Type-Options` at all.

The order a request meets them now, outermost first:

    SecurityHeadersMiddleware -> CORSMiddleware -> CrossSiteRequestGuard

No lifespan, so no model loads and no graph builds. Every response here is
produced by middleware or by a route that does not need one.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import api
from auth.middleware import SECURITY_HEADERS


@pytest.fixture
def client():
    return TestClient(api.app)


def test_the_stack_is_registered_in_the_documented_order():
    """Read outermost first, which is the reverse of the add_middleware calls."""
    outermost_first = [entry.cls.__name__ for entry in api.app.user_middleware]

    assert outermost_first[:3] == [
        "SecurityHeadersMiddleware",
        "CORSMiddleware",
        "CrossSiteRequestGuard",
    ]


class TestEveryResponseCarriesThem:
    def test_a_plain_response(self, client):
        response = client.get("/api/health")

        for header in SECURITY_HEADERS:
            assert header in response.headers, header

    def test_a_cross_site_refusal(self, client):
        """The one that had none. It is produced inside the guard, which used
        to sit outside the headers."""
        response = client.post(
            "/api/ask",
            json={"question": "what is a workflow"},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )

        assert response.status_code == 403
        assert response.json()["error"]["code"] == "cross_site_request"
        for header in SECURITY_HEADERS:
            assert header in response.headers, header

    def test_a_cors_preflight(self, client):
        """Answered by CORSMiddleware without reaching a route."""
        response = client.options(
            "/api/ask",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )

        for header in SECURITY_HEADERS:
            assert header in response.headers, header

    def test_a_route_that_does_not_exist(self, client):
        response = client.get("/api/there-is-no-such-route")

        for header in SECURITY_HEADERS:
            assert header in response.headers, header
