"""The fetch stage, which nothing exercised.

`scrape.py` is the entry point to the whole pipeline and was the least covered
file in it (31%), because every suite downstream replaces it with a fake. What
matters here is not the happy path but the order of the fallbacks: a page that
404s, a page with no article in it, and a fetch that fails outright all end up
in the same place, and a page already on disk must survive all three.

No network and no database: httpx and the Tavily client are both replaced.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ingestion_pipeline import scrape
from ingestion_pipeline.document import document_key

URL = "https://example.invalid/a/page"
ARTICLE_HTML = '<html><body><main><h1>Title</h1><p>Real body text here.</p></main></body></html>'


class FakeResponse:
    def __init__(self, status_code=200, text="", headers=None, url=None):
        self.status_code = status_code
        self.text = text
        # What a real page sends. A response with no content type is refused.
        self.headers = {"content-type": "text/html; charset=utf-8", **(headers or {})}
        # Where the fetch ended up after redirects. None is "not recorded".
        self.url = url


class FakeTavily:
    """Stands in for the browser-backed extractor."""

    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def extract(self, **kwargs):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def tavily_page(markdown: str) -> dict:
    return {"results": [{"raw_content": markdown}], "failed_results": []}


@pytest.fixture
def out(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def no_network(monkeypatch):
    """Nothing in this module may reach the network by accident."""
    def refuse(*a, **k):
        raise AssertionError("the test made a real HTTP request")
    monkeypatch.setattr(scrape.httpx, "get", refuse)
    monkeypatch.setattr(scrape, "_shared_client", refuse)


def stub_fetch(monkeypatch, response):
    def get(*a, **k):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(scrape.httpx, "get", get)


def written(out: Path, url: str = URL) -> str:
    return (out / f"{document_key(url)}.md").read_text()


class TestTheHappyPath:
    def test_a_page_with_an_article_is_written_as_markdown(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, FakeResponse(200, ARTICLE_HTML))
        path = scrape.scrape_url(URL, out)

        assert path is not None and path.exists()
        assert "Real body text here." in path.read_text()

    def test_the_front_matter_carries_what_a_citation_needs(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, FakeResponse(
            200, ARTICLE_HTML,
            {"etag": 'W/"abc"', "last-modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
        ))
        scrape.scrape_url(URL, out)
        text = written(out)

        assert f"source_url: {URL}" in text
        # Recorded because they are exactly what a conditional request sends
        # back, so a refresh needs no other bookkeeping to be cheap.
        assert 'etag: W/"abc"' in text
        assert "last_modified: Wed, 01 Jan 2026 00:00:00 GMT" in text
        assert "fetched_at: " in text

    def test_validators_the_server_did_not_send_are_left_out(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, FakeResponse(200, ARTICLE_HTML))
        scrape.scrape_url(URL, out)
        text = written(out)

        assert "etag:" not in text
        assert "last_modified:" not in text
        assert f"source_url: {URL}" in text


class TestNotFetchingTwice:
    def test_a_page_already_on_disk_is_not_fetched_again(
        self, out, monkeypatch, no_network
    ):
        target = out / f"{document_key(URL)}.md"
        target.write_text("---\nsource_url: x\n---\n\nold text")

        # no_network would raise if this fetched.
        path = scrape.scrape_url(URL, out)

        assert path == target
        assert "old text" in target.read_text()

    def test_overwrite_fetches_a_page_that_is_already_there(
        self, out, monkeypatch, no_network
    ):
        target = out / f"{document_key(URL)}.md"
        target.write_text("---\nsource_url: x\n---\n\nold text")
        stub_fetch(monkeypatch, FakeResponse(200, ARTICLE_HTML))

        scrape.scrape_url(URL, out, overwrite=True)

        assert "old text" not in target.read_text()
        assert "Real body text here." in target.read_text()


class TestFallingBackToTavily:
    """Three different failures, one fallback. That is the design: a page a
    browser could still render is worth one more attempt whatever went wrong."""

    @pytest.mark.parametrize(
        "response,reason",
        [
            (FakeResponse(404, ""), "a dead link"),
            (FakeResponse(500, ""), "a server error"),
            (FakeResponse(200, "<html><body><script>var x = 1</script></body></html>"),
             "no article in the html"),
        ],
    )
    def test_the_fallback_runs_and_its_content_is_kept(
        self, out, monkeypatch, no_network, response, reason
    ):
        stub_fetch(monkeypatch, response)
        tavily = FakeTavily(tavily_page("# From the browser\n\nBody from tavily."))

        path = scrape.scrape_url(URL, out, client=tavily)

        assert tavily.calls == 1, reason
        assert path is not None
        assert "Body from tavily." in path.read_text()

    def test_a_fetch_that_never_answers_also_falls_back(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, httpx.ConnectError("no route"))
        tavily = FakeTavily(tavily_page("Body from tavily."))

        path = scrape.scrape_url(URL, out, client=tavily)

        assert tavily.calls == 1
        assert path is not None and "Body from tavily." in path.read_text()

    def test_the_fallback_records_no_validators(self, out, monkeypatch, no_network):
        """They belonged to a response that did not produce the text, and
        sending them back later would claim a version this file is not."""
        stub_fetch(monkeypatch, FakeResponse(
            200, "<html><body><script>var x = 1</script></body></html>",
            {"etag": 'W/"stale"', "last-modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
        ))
        tavily = FakeTavily(tavily_page("Body from tavily."))

        scrape.scrape_url(URL, out, client=tavily)
        text = written(out)

        assert 'W/"stale"' not in text
        assert "etag:" not in text
        assert "last_modified:" not in text


class TestWhenEverythingFails:
    def test_nothing_is_written_and_none_is_returned(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, FakeResponse(404, ""))
        tavily = FakeTavily({"results": [], "failed_results": []})

        assert scrape.scrape_url(URL, out, client=tavily) is None
        assert list(out.iterdir()) == []

    def test_a_stale_page_is_kept_rather_than_emptied(
        self, out, monkeypatch, no_network
    ):
        """The one that matters. A refresh that cannot reach the source must
        leave the version already indexed alone, not replace it with nothing."""
        target = out / f"{document_key(URL)}.md"
        target.write_text("---\nsource_url: x\n---\n\nthe good old text")
        stub_fetch(monkeypatch, FakeResponse(500, ""))
        tavily = FakeTavily({"results": [], "failed_results": []})

        path = scrape.scrape_url(URL, out, client=tavily, overwrite=True)

        assert path == target
        assert "the good old text" in target.read_text()

    def test_a_tavily_that_raises_is_not_fatal(self, out, monkeypatch, no_network):
        stub_fetch(monkeypatch, FakeResponse(404, ""))
        tavily = FakeTavily(RuntimeError("tavily is down"))

        assert scrape.scrape_url(URL, out, client=tavily) is None

    def test_a_response_of_the_wrong_shape_is_refused(self, monkeypatch):
        assert scrape._tavily_markdown(URL, FakeTavily(["not", "a", "dict"])) is None

    def test_an_empty_extract_is_refused(self, monkeypatch):
        payload = {"results": [{"raw_content": "   "}], "failed_results": []}
        assert scrape._tavily_markdown(URL, FakeTavily(payload)) is None

    def test_a_rejected_url_is_reported_not_swallowed(self, monkeypatch, caplog):
        payload = {"results": [], "failed_results": [{"url": URL, "error": "blocked"}]}
        with caplog.at_level("WARNING"):
            assert scrape._tavily_markdown(URL, FakeTavily(payload)) is None
        assert "blocked" in caplog.text


class TestWhatIsNeverKept:
    """Found by a stress run: each of these was fetched and indexed, or sent
    to Tavily, when it should have stopped at the door."""

    @pytest.mark.parametrize(
        "url",
        ["file:///etc/passwd", "javascript:alert(1)", "ftp://example.invalid/x",
         "not a url", "", "https://"],
    )
    def test_a_non_web_address_is_neither_fetched_nor_sent_to_tavily(
        self, out, monkeypatch, no_network, url
    ):
        tavily = FakeTavily(tavily_page("should never be asked"))
        assert scrape.scrape_url(url, out, client=tavily) is None
        assert tavily.calls == 0
        assert list(out.iterdir()) == []

    @pytest.mark.parametrize(
        "content_type", ["application/json", "text/plain; charset=utf-8", "image/png"]
    )
    def test_a_response_that_is_not_a_page_is_not_kept(
        self, out, monkeypatch, no_network, content_type
    ):
        stub_fetch(monkeypatch, FakeResponse(
            200, '{"slideshow": {"author": "Yours Truly"}}',
            {"content-type": content_type},
        ))
        tavily = FakeTavily(tavily_page("the same data, via tavily"))

        assert scrape.scrape_url(URL, out, client=tavily) is None
        assert tavily.calls == 0

    def test_an_html_page_with_a_charset_is_kept(self, out, monkeypatch, no_network):
        stub_fetch(monkeypatch, FakeResponse(
            200, ARTICLE_HTML, {"content-type": "text/html; charset=utf-8"}
        ))
        assert scrape.scrape_url(URL, out) is not None

    def test_a_redirect_to_another_host_is_not_cited_to_this_one(
        self, out, monkeypatch, no_network
    ):
        stub_fetch(monkeypatch, FakeResponse(
            200, ARTICLE_HTML, url="https://somewhere-else.invalid/page"
        ))
        tavily = FakeTavily(tavily_page("followed the same redirect"))

        assert scrape.scrape_url(URL, out, client=tavily) is None
        assert tavily.calls == 0

    def test_a_response_with_no_content_type_is_not_kept(
        self, out, monkeypatch, no_network
    ):
        response = FakeResponse(200, ARTICLE_HTML)
        response.headers = {}
        stub_fetch(monkeypatch, response)
        assert scrape.scrape_url(URL, out, client=FakeTavily(tavily_page("x"))) is None

    @pytest.mark.parametrize(
        "url",
        ["http://localhost/x", "http://127.0.0.1/", "http://10.0.0.5/admin",
         "http://169.254.169.254/latest/meta-data", "http://postgres:5432/",
         "http://[::1]/", "http://printer.local/"],
    )
    def test_an_internal_address_is_never_fetched(self, out, monkeypatch, no_network, url):
        tavily = FakeTavily(tavily_page("should never be asked"))
        assert scrape.scrape_url(url, out, client=tavily) is None
        assert tavily.calls == 0

    def test_an_address_longer_than_any_page_is_refused(self, out, monkeypatch, no_network):
        tavily = FakeTavily(tavily_page("should never be asked"))
        long_url = "https://example.invalid/" + "a" * 3000
        assert scrape.scrape_url(long_url, out, client=tavily) is None
        assert tavily.calls == 0

    @pytest.mark.parametrize("final_status", [200, 403, 404])
    def test_a_redirect_hop_to_another_host_is_refused_whatever_it_returns(
        self, out, monkeypatch, no_network, final_status
    ):
        """It used to be checked only when the final answer was a 200, so a
        cross-host 404 fell through to Tavily, which follows the same redirect."""
        answers = [
            FakeResponse(302, headers={"location": "https://somewhere-else.invalid/x"}),
            FakeResponse(final_status, ARTICLE_HTML),
        ]
        requested = []

        def get(url, *a, **k):
            requested.append(url)
            return answers.pop(0)

        monkeypatch.setattr(scrape.httpx, "get", get)
        tavily = FakeTavily(tavily_page("followed the same redirect"))

        assert scrape.scrape_url(URL, out, client=tavily) is None
        assert tavily.calls == 0
        assert requested == [URL], "the other host was requested before being refused"

    def test_a_redirect_hop_to_an_internal_address_is_never_requested(
        self, out, monkeypatch, no_network
    ):
        answers = [FakeResponse(302, headers={"location": "http://169.254.169.254/"})]
        requested = []

        def get(url, *a, **k):
            requested.append(url)
            return answers.pop(0)

        monkeypatch.setattr(scrape.httpx, "get", get)
        assert scrape.scrape_url(URL, out) is None
        assert requested == [URL]

    def test_a_same_host_redirect_chain_is_followed(self, out, monkeypatch, no_network):
        answers = [
            FakeResponse(301, headers={"location": "/a/moved"}),
            FakeResponse(200, ARTICLE_HTML),
        ]
        monkeypatch.setattr(scrape.httpx, "get", lambda *a, **k: answers.pop(0))
        assert scrape.scrape_url(URL, out) is not None

    def test_a_redirect_on_the_same_host_is_fine(self, out, monkeypatch, no_network):
        """http to https, www or not, a moved path: the same site's own page."""
        stub_fetch(monkeypatch, FakeResponse(
            200, ARTICLE_HTML, url="https://www.example.invalid/a/page-moved"
        ))
        assert scrape.scrape_url(URL, out) is not None


class TestFetchRetries:
    def test_a_busy_server_is_retried(self, monkeypatch):
        """429 and 5xx arrive as responses, not exceptions, and were never
        retried while a bad address was."""
        answers = [FakeResponse(503), FakeResponse(200, ARTICLE_HTML)]
        monkeypatch.setattr(scrape.httpx, "get", lambda *a, **k: answers.pop(0))
        monkeypatch.setattr("ingestion_pipeline.retry.time.sleep", lambda s: None)

        response = scrape._fetch_html(URL)

        assert response is not None and response.status_code == 200
        assert answers == []

    def test_a_404_is_not_retried(self, monkeypatch):
        calls = {"n": 0}

        def get(*a, **k):
            calls["n"] += 1
            return FakeResponse(404)

        monkeypatch.setattr(scrape.httpx, "get", get)
        assert scrape._fetch_html(URL).status_code == 404
        assert calls["n"] == 1

    def test_connecting_has_its_own_short_timeout(self, monkeypatch):
        """A host that never answers held a request for 93 s."""
        seen = {}

        def get(*a, timeout=None, **k):
            seen["timeout"] = timeout
            return FakeResponse(200, ARTICLE_HTML)

        monkeypatch.setattr(scrape.httpx, "get", get)
        scrape._fetch_html(URL)

        assert seen["timeout"].connect == scrape.FETCH_CONNECT_TIMEOUT_SECONDS
        assert seen["timeout"].connect < scrape.FETCH_TIMEOUT_SECONDS


class TestOneBadReviewDropsNothingElse:
    def test_malformed_reviews_are_skipped_and_good_ones_kept(self):
        from types import SimpleNamespace

        from ingestion_pipeline.document import group_reviews

        good = SimpleNamespace(url=URL, title="t", relevant_evidence="kept")
        documents = group_reviews([
            None,
            SimpleNamespace(url=123, title="", relevant_evidence="x"),
            SimpleNamespace(url=URL + "/2", title="", relevant_evidence=None),
            good,
        ])

        assert [d.url for d in documents] == [URL]

    def test_a_review_with_no_title_is_kept(self):
        from types import SimpleNamespace

        from ingestion_pipeline.document import group_reviews

        documents = group_reviews([SimpleNamespace(url=URL, relevant_evidence="e")])
        assert [(d.url, d.title) for d in documents] == [(URL, "")]


class TestOneStoredSpelling:
    """A page first seen as #frag or in capitals was missed by every later
    lookup and recorded a second time. Now every address is stored one way."""

    @pytest.mark.parametrize(
        "given,stored",
        [
            ("https://example.org/#frag", "https://example.org/"),
            ("HTTPS://EXAMPLE.ORG/Path", "https://example.org/Path"),
            ("https://user:pass@example.org/", "https://example.org/"),
            ("https://example.org:443/a?b=1", "https://example.org/a?b=1"),
            ("http://example.org:80/", "http://example.org/"),
            ("https://example.org:8443/", "https://example.org:8443/"),
            ("  https://example.org/a  ", "https://example.org/a"),
        ],
    )
    def test_normal_url(self, given, stored):
        from ingestion_pipeline.document import normal_url

        assert normal_url(given) == stored

    def test_reviews_are_stored_under_the_normal_spelling(self):
        from types import SimpleNamespace

        from ingestion_pipeline.document import group_reviews

        documents = group_reviews([
            SimpleNamespace(url="https://Example.org/#top", title="t", relevant_evidence="e"),
            SimpleNamespace(url="https://example.org/", title="t", relevant_evidence="e"),
        ])
        assert [d.url for d in documents] == ["https://example.org/"]


class TestFetchRetriesUnchanged:
    def test_a_transient_failure_is_retried(self, monkeypatch):
        calls = {"n": 0}

        def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] < 2:
                raise httpx.ConnectError("reset")
            return FakeResponse(200, ARTICLE_HTML)

        monkeypatch.setattr(scrape.httpx, "get", flaky)
        monkeypatch.setattr(scrape, "with_retries", scrape.with_retries)

        response = scrape._fetch_html(URL)

        assert calls["n"] == 2
        assert response is not None and response.status_code == 200

    def test_a_fetch_that_keeps_failing_returns_none_rather_than_raising(
        self, monkeypatch
    ):
        """scrape_url reads the result, so a raise here would take out the
        whole run instead of falling through to the fallback."""
        def always(*a, **k):
            raise httpx.ConnectError("no route")

        monkeypatch.setattr(scrape.httpx, "get", always)
        assert scrape._fetch_html(URL) is None
