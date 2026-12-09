"""Fetch one external page and save its main content as markdown.

The file written here is the pipeline's source text: it is what gets chunked,
embedded and indexed, and its front matter is what turns a local path back into
a public URL for citations.

Three stages, in order, and the order is the point:

    fetch       HTML over HTTP, keeping the response headers
    extract     the article only, from the HTML tree      (extract.py)
    preprocess  markup that is not content, from markdown (preprocess_markdown.py)

Extraction has to see HTML. Deciding that a block is navigation rather than
content is a question about the document tree, and after conversion to markdown
a nav item is indistinguishable from a bulleted list of links inside the
article. So this fetches HTML itself rather than asking a service for markdown.

Fetching directly also makes extraction testable offline against saved pages,
and leaves the choice of extractor in this repository rather than in a service.

Refreshing a page that has already been ingested is not handled here yet. The
ETag and Last-Modified are recorded in the front matter because they cost two
lines and are exactly what a conditional request will send back later.

Tavily stays as the fallback for pages that come back empty, which in practice
means client-rendered pages that need a browser to produce their content.

One URL per call, and call it while holding that document's lock: the file
checks here are otherwise a time-of-check-to-time-of-use race, and two requests
both pay to fetch the same page.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from dotenv import load_dotenv
from tavily import TavilyClient

from ingestion_pipeline import document as layout
from ingestion_pipeline.document import atomic_write_text, document_key
from ingestion_pipeline.extract import extract_main_content
from ingestion_pipeline.preprocess_markdown import preprocess_markdown
from ingestion_pipeline.retry import is_transient_fetch, is_transient_httpx, with_retries

log = logging.getLogger(__name__)

FETCH_TIMEOUT_SECONDS = float(os.environ.get("FETCH_TIMEOUT_SECONDS", "30"))

# Connecting is separate from reading. A host that never answers used to hold
# the request for three attempts of the full 30 s, 93 s in all, against a 40 s
# deep-search budget. A reachable server connects in well under a second.
FETCH_CONNECT_TIMEOUT_SECONDS = float(
    os.environ.get("FETCH_CONNECT_TIMEOUT_SECONDS", "8")
)

# What a page is. A JSON API or a plain-text file extracted "successfully" and
# was indexed as a citable passage of raw data.
HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")

# Longer than any real page address. A 100,000-character one reached httpx and
# then Tavily.
MAX_URL_CHARS = 2048

# Redirects are followed by hand, one checked hop at a time.
MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class RedirectRefused(Exception):
    """A redirect that must not be followed, and must not be retried through
    Tavily either: it would follow the same redirect."""

# Sent so sites that vary on it serve the same document a browser would get.
# Identifying rather than impersonating: a site that wants to refuse us can.
USER_AGENT = os.environ.get(
    "FETCH_USER_AGENT",
    "TheVault/0.1 (+internal knowledge assistant; contact: it@company.invalid)",
)

_client_lock = threading.Lock()
_client: TavilyClient | None = None


def _front_matter(
    url: str, etag: str | None = None, last_modified: str | None = None
) -> str:
    """The header parser.py reads to resolve a citation back to its source.

    ETag and Last-Modified are recorded because they are what the next run sends
    back as conditional headers. Keeping them beside the page means a refresh
    needs no other bookkeeping to be cheap.
    """
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [
        "---",
        f"source_url: {url}",
        f"etag: {etag}" if etag else None,
        f"last_modified: {last_modified}" if last_modified else None,
        f"fetched_at: {fetched_at}",
        "---",
    ]
    return "\n".join(line for line in lines if line) + "\n\n"


def _clean_markdown(html: str, url: str) -> str | None:
    """HTML in, the article as markdown out, or None when there is no article."""
    article = extract_main_content(html, url)
    if not article:
        return None

    cleaned = preprocess_markdown(article)
    return cleaned or None


def is_web_url(url: str) -> bool:
    """An http or https address with a host: the only thing worth fetching.

    Checked before anything leaves the machine. `file:`, `javascript:`, `ftp:`
    and bare words were refused by httpx, but only after three retries, and
    were then handed to Tavily, an outside service, anyway.
    """
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS:
        return False
    try:
        parts = urlparse(url.strip())
        httpx.URL(url.strip())
    except (ValueError, httpx.InvalidURL):
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def is_public_host(host: str | None) -> bool:
    """Whether fetching from `host` stays on the public internet.

    A search result is outside input. Without this it could point the backend
    at localhost, a Docker service such as `postgres`, a private address, or
    the cloud metadata address. Every address the name resolves to must be
    public. A name that does not resolve is left to fail at the fetch.
    """
    host = (host or "").lower().rstrip(".")
    if not host or host == "localhost" or "." not in host:
        return False
    if host.endswith((".localhost", ".local", ".internal", ".lan")):
        return False
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return True
    try:
        return all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses)
    except ValueError:
        return False


def _host(url: str) -> str:
    host = (urlparse(str(url)).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def same_site_hop(start: str, target: str) -> bool:
    """Whether a redirect from `start` may be followed to `target`.

    The same site, www or not, and a public web address. Shared with the
    weekend refresh of external pages, so the two fetches cannot disagree.
    """
    return (
        _host(target) == _host(start)
        and is_web_url(target)
        and is_public_host(urlparse(target).hostname)
    )


def _fetch_html(url: str) -> httpx.Response | None:
    headers = {"User-Agent": USER_AGENT}

    def get() -> httpx.Response:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            response = httpx.get(
                current,
                headers=headers,
                follow_redirects=False,
                timeout=httpx.Timeout(
                    FETCH_TIMEOUT_SECONDS, connect=FETCH_CONNECT_TIMEOUT_SECONDS
                ),
            )
            location = (
                response.headers.get("location")
                if response.status_code in REDIRECT_STATUSES
                else None
            )
            if not location:
                break
            # Checked before it is requested, whatever the final status. Letting
            # httpx follow and checking afterwards only caught a redirect that
            # ended in a 200, and had already requested every hop on the way.
            target = urljoin(current, location)
            if not same_site_hop(url, target):
                raise RedirectRefused(f"redirect to {_host(target) or 'an invalid address'}")
            current = target
        else:
            raise RedirectRefused("too many redirects")

        if response.status_code == 429 or response.status_code >= 500:
            # A response, not an exception, so without this a busy or failing
            # server was never retried while a bad address was, three times.
            raise httpx.HTTPStatusError(
                f"HTTP {response.status_code}",
                request=getattr(response, "request", None),
                response=response,
            )
        return response

    try:
        return with_retries(
            get, description=f"fetch {url}", should_retry=is_transient_httpx
        )
    except RedirectRefused:
        raise
    except Exception as err:
        log.warning("fetch failed for %s: %s", url, err)
        return None


def _tavily_markdown(url: str, client: TavilyClient | None) -> str | None:
    """Fallback for pages that need a browser to produce their content."""
    try:
        active = client or _shared_client()
        response = with_retries(
            lambda: active.extract(urls=[url], format="markdown", extract_depth="advanced"),
            description=f"tavily extract {url}",
            should_retry=is_transient_fetch,
        )
    except Exception as err:
        log.warning("tavily extract failed for %s: %s", url, err)
        return None

    if not isinstance(response, dict):
        log.warning("unexpected extract response for %s: %r", url, type(response))
        return None

    for failure in response.get("failed_results", []) or []:
        log.warning("extract rejected %s (%s)", failure.get("url"), failure.get("error"))

    for result in response.get("results", []) or []:
        content = (result.get("raw_content") or "").strip()
        if content:
            # Already markdown, so only the syntactic pass applies. Tavily has
            # done its own structural extraction; this is not as good as running
            # extract.py over HTML, which is why it is the fallback.
            return preprocess_markdown(content) or None

    return None


def scrape_url(
    url: str,
    output_dir: Path | None = None,
    client: TavilyClient | None = None,
    *,
    overwrite: bool = False,
) -> Path | None:
    """Return the local markdown for `url`, fetching only when it is worth it.

    Returns the path whenever a usable page is on disk afterwards, whether this
    call fetched it or an earlier one did, so the caller cannot tell a cache hit
    from a fetch and does not need to. Returns None only when there is no page.

    `overwrite` re-fetches a page that is already on disk. Deciding whether a
    stored page is stale is not this function's job and is not implemented yet.
    """
    output_dir = output_dir or layout.FETCHED_DIR
    destination = output_dir / f"{document_key(url)}.md"
    exists = destination.exists()

    if exists and not overwrite:
        return destination

    if not is_web_url(url) or not is_public_host(urlparse(url).hostname):
        log.warning(
            "not a public web address, not fetched: %r", url[:200] if url else url
        )
        return destination if exists else None

    try:
        response = _fetch_html(url)
    except RedirectRefused as err:
        log.warning("%s, not kept: %s", err, url)
        return destination if exists else None
    markdown = None
    etag = last_modified = None

    if response is not None and response.status_code == 200:
        final = getattr(response, "url", None)
        if final is not None and _host(final) != _host(url):
            # The text would be cited to an address it did not come from. An
            # open redirect in one search result could put any site's words
            # under another's name. Nothing is kept, and Tavily is not asked,
            # because it would follow the same redirect.
            log.warning("redirected to another host, not kept: %s -> %s", url, final)
            return destination if exists else None

        content_type = response.headers.get("content-type", "").lower()
        if not content_type.startswith(HTML_CONTENT_TYPES):
            # Data, not a page. Tavily would return the same data.
            log.warning("not an html page (%s), not kept: %s", content_type, url)
            return destination if exists else None

        etag = response.headers.get("etag")
        last_modified = response.headers.get("last-modified")
        markdown = _clean_markdown(response.text, url)
        if markdown is None:
            log.info("no article in the HTML, trying tavily: %s", url)
    elif response is not None:
        log.warning("fetch returned %s for %s", response.status_code, url)

    if markdown is None:
        # Either the fetch failed outright or the page carried no article. Both
        # are cases where a browser-backed extractor can still succeed.
        markdown = _tavily_markdown(url, client)
        etag = last_modified = None

    if markdown is None:
        # A stale page still answers better than nothing, and its front matter
        # records when it was fetched, so the staleness stays visible.
        log.warning("no content extracted: %s", url)
        return destination if exists else None

    atomic_write_text(
        destination, _front_matter(url, etag, last_modified) + markdown
    )
    log.info("scraped %s (%s chars)", destination.name, f"{len(markdown):,}")

    return destination


def _shared_client() -> TavilyClient:
    """One client for the process, built on first use.

    TavilyClient holds a requests session, so rebuilding it per document threw
    away connection reuse on exactly the path that is latency-bound.
    """
    global _client

    with _client_lock:
        if _client is None:
            load_dotenv()
            api_key = os.getenv("TAVILY_API_KEY")
            if not api_key:
                raise RuntimeError("TAVILY_API_KEY is required to scrape pages.")
            _client = TavilyClient(api_key=api_key)

    return _client


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+", help="URLs to scrape")
    parser.add_argument("--output-dir", type=Path, default=layout.FETCHED_DIR)
    parser.add_argument(
        "--overwrite", action="store_true", help="re-fetch pages already on disk"
    )
    args = parser.parse_args()

    written = [
        path
        for url in dict.fromkeys(args.urls)
        if (path := scrape_url(url, args.output_dir, overwrite=args.overwrite))
    ]
    print(f"\n{len(written)} page(s) available in {args.output_dir}")


if __name__ == "__main__":
    main()
