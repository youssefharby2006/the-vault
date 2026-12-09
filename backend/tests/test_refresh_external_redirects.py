"""The weekend refresh holds external pages to the ingestion pipeline's rules.

A stored page that later redirected to another site was re-indexed with that
site's text under its own address, and a redirect could send the sweep to an
internal address. The knowledge base keeps following redirects itself,
because its pages move between HubSpot hosts on purpose.

No network: httpx.get is replaced and every request recorded.
"""

from __future__ import annotations

import inspect

from refresh import fetch, sweep
from refresh.fetch import Outcome, conditional_get

PAGE = "https://example.invalid/guide"
HTML = "<html><body><main><p>Real text.</p></main></body></html>"


class FakeResponse:
    def __init__(self, status_code=200, text=HTML, headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def stub(monkeypatch, *answers):
    requested = []
    queue = list(answers)

    def get(url, *a, **k):
        requested.append((url, k.get("follow_redirects")))
        return queue.pop(0)

    monkeypatch.setattr(fetch.httpx, "get", get)
    return requested


class TestExternalPages:
    def test_a_redirect_to_another_site_fails_the_check_and_is_not_followed(
        self, monkeypatch
    ):
        requested = stub(
            monkeypatch,
            FakeResponse(301, headers={"location": "https://elsewhere.invalid/"}),
            FakeResponse(200),
        )

        result = conditional_get(PAGE, external=True)

        assert result.outcome is Outcome.FAILED
        assert [url for url, _ in requested] == [PAGE]

    def test_a_redirect_to_an_internal_address_is_never_requested(self, monkeypatch):
        requested = stub(
            monkeypatch, FakeResponse(302, headers={"location": "http://169.254.169.254/"})
        )

        assert conditional_get(PAGE, external=True).outcome is Outcome.FAILED
        assert [url for url, _ in requested] == [PAGE]

    def test_a_stored_internal_address_is_never_requested(self, monkeypatch):
        requested = stub(monkeypatch)

        result = conditional_get("http://localhost:8000/api/health", external=True)

        assert result.outcome is Outcome.FAILED
        assert requested == []

    def test_a_refusal_is_never_counted_as_missing(self, monkeypatch):
        """FR-25: only a real 404 or 410 is evidence a page is gone."""
        stub(monkeypatch, FakeResponse(301, headers={"location": "https://elsewhere.invalid/"}))
        assert conditional_get(PAGE, external=True).outcome is not Outcome.MISSING

    def test_a_redirect_on_the_same_site_is_followed(self, monkeypatch):
        requested = stub(
            monkeypatch,
            FakeResponse(301, headers={"location": "/guide-moved"}),
            FakeResponse(200),
        )

        result = conditional_get(PAGE, external=True)

        assert result.outcome is Outcome.CHANGED
        assert [url for url, _ in requested] == [PAGE, "https://example.invalid/guide-moved"]
        assert all(follow is False for _, follow in requested)


class TestTheKnowledgeBaseIsUnchanged:
    def test_it_still_lets_httpx_follow_redirects(self, monkeypatch):
        requested = stub(monkeypatch, FakeResponse(200))

        assert conditional_get("https://knowledge.hubspot.com/x").outcome is Outcome.CHANGED
        assert requested == [("https://knowledge.hubspot.com/x", True)]

    def test_the_sweep_asks_for_external_rules_only_for_external_pages(self):
        source = inspect.getsource(sweep._refresh_locked)
        assert "external=candidate.origin == EXTERNAL_ORIGIN" in source
