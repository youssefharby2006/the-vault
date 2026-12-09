"""Read-only Notion REST client.

Read-only on purpose, like the ClickUp client: this connector exists to bring
documents in, and nothing here can write to a page. The integration should be
created with read capabilities only, so the posture is enforced twice.

Four behaviours worth knowing before changing anything:

Requests can be paced. Notion allows an average of 3 a second per integration,
and rendering one page costs several requests, so the pacing is here rather
than left to the retry to absorb. 429 is obeyed, not just retried: when Notion
says Retry-After, waiting that long beats a backoff that guesses.

Every wait ends on shutdown. The poll runs on a worker thread nothing else can
interrupt, and a 429 can ask for a minute, so the pacing and the Retry-After
sleep both return early by raising NotionStopped when the stop event is set,
as the ClickUp client does.

A 404 with code `object_not_found` is a fact, not a failure. It means the page
is deleted, trashed past recovery, or no longer shared with the integration,
and is raised as PageGone. The cleanup confirms page-level misses across
several runs before removing anything. A missing child block is never
evidence its page is gone.

File download URLs are signed and expire within the hour, so `download_file`
is called with a URL read moments ago and sends no Authorization header: the
signature in the URL is the credential, the host is S3 rather than Notion,
and the integration token is a credential for the whole workspace.
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from typing import Any, Callable

import httpx

from ingestion_pipeline.retry import is_transient_httpx, with_retries
from notion import config
from notion.blocks import RenderedPage, render_page
from notion.model import NotionComment, Page, plain_text

log = logging.getLogger(__name__)

PAGE_SIZE = 100


class NotionError(RuntimeError):
    """The API answered, but not with something usable."""


class PageGone(NotionError):
    """The page is deleted or no longer shared. Not a transient failure."""


class FileTooLarge(NotionError):
    """The streamed bytes passed the ceiling. The same file will do it again."""


class NotionStopped(NotionError):
    """The caller asked to stop while a request was waiting its turn."""


class _Pacer:
    """Smallest possible rate limiter: a minimum gap between requests."""

    def __init__(self, per_minute: int):
        # 0 is no pacing at all, not a sixty second gap.
        self._min_interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self, stop: threading.Event | None = None) -> None:
        if stop is not None and stop.is_set():
            raise NotionStopped("stopped before calling Notion")
        if self._min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next_allowed - now
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if delay > 0:
            _pause(delay, stop)


def _pause(seconds: float, stop: threading.Event | None) -> None:
    """Sleep, unless asked to stop first, which raises NotionStopped."""
    if stop is None:
        time.sleep(seconds)
    elif stop.wait(seconds):
        raise NotionStopped("stopped while waiting to call Notion")


def _is_gone(response: httpx.Response) -> bool:
    """Whether a 404 is Notion positively saying the object does not exist."""
    if response.status_code != 404:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("code") == "object_not_found"


def _next_cursor(body: dict[str, Any], seen: set[str], where: str) -> str:
    """The cursor for the next page. Raises when it is missing or repeated."""
    cursor = body.get("next_cursor")
    if not cursor:
        raise NotionError(f"{where}: pagination is incomplete (missing cursor)")
    cursor = str(cursor)
    if cursor in seen:
        raise NotionError(f"{where}: pagination did not advance (cursor repeated)")
    seen.add(cursor)
    return cursor


class NotionClient:
    """Everything this connector asks of Notion."""

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        per_minute: int | None = None,
        stop: threading.Event | None = None,
    ):
        self._stop = stop
        self._token = token if token is not None else config.TOKEN
        self._base = (base_url or config.API_BASE).rstrip("/")
        self._pacer = _Pacer(
            config.MAX_REQUESTS_PER_MINUTE if per_minute is None else per_minute
        )
        self._owns_client = client is None
        self._client = client or httpx.Client(
            headers={
                "Authorization": f"Bearer {self._token}",
                "Notion-Version": config.NOTION_VERSION,
                "Accept": "application/json",
            },
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            follow_redirects=True,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "NotionClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ---------------------------------------------------------------- requests

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base}/{path.lstrip('/')}"

        def attempt() -> dict[str, Any]:
            self._pacer.wait(self._stop)
            response = self._client.request(method, url, params=params, json=json)

            if response.status_code == 429:
                self._sleep_for_retry_after(response)
                response.raise_for_status()

            if _is_gone(response):
                raise PageGone(f"{path}: object_not_found")

            response.raise_for_status()

            try:
                body = response.json()
            except ValueError as err:
                raise NotionError(f"{path} returned non-JSON: {err}") from err
            if not isinstance(body, dict):
                raise NotionError(f"{path} returned {type(body).__name__}, expected an object")
            return body

        def retryable(err: BaseException) -> bool:
            # PageGone is a fact, NotionStopped a shutdown and NotionError a
            # shape problem; none of them changes on the next attempt.
            if isinstance(err, NotionError):
                return False
            return is_transient_httpx(err)

        return with_retries(attempt, description=f"{method} {path}", should_retry=retryable)

    def _sleep_for_retry_after(self, response: httpx.Response, cap: float = 120.0) -> None:
        raw = response.headers.get("retry-after", "")
        try:
            delay = min(float(raw), cap)
        except ValueError:
            delay = 5.0
        log.warning("rate limited by Notion, waiting %.0fs", delay)
        _pause(max(0.0, delay), self._stop)

    def _paginate(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Every result of one paginated endpoint, in API order.

        No page count, by the ruling that counts are unbounded: a fixed count
        ended a long page partway and said nothing, which the caller then
        diffed as though the rest had been deleted. Ends when Notion says
        there is no more, on shutdown, or with an error when a cursor comes
        back that was already read. An error rather than a stop, so nothing
        partial is ever returned.
        """
        results: list[dict[str, Any]] = []
        cursor: str | None = None
        seen: set[str] = set()

        for page in itertools.count():
            if method == "GET":
                page_params = dict(params or {})
                page_params["page_size"] = PAGE_SIZE
                if cursor:
                    page_params["start_cursor"] = cursor
                body = self._request(method, path, params=page_params)
            else:
                page_json = dict(json or {})
                page_json["page_size"] = PAGE_SIZE
                if cursor:
                    page_json["start_cursor"] = cursor
                body = self._request(method, path, json=page_json)

            page_results = body.get("results")
            if not isinstance(page_results, list) or any(not isinstance(entry, dict) for entry in page_results):
                raise NotionError(f"{path} returned an invalid 'results' array")
            if not isinstance(body.get("has_more"), bool):
                raise NotionError(f"{path} returned no boolean 'has_more'")
            results.extend(page_results)

            if not body.get("has_more"):
                return results
            cursor = _next_cursor(body, seen, f"{path} at page {page}")

        raise AssertionError("unreachable")

    # ------------------------------------------------------------------- pages

    def pages_edited_since(self, cursor_ms: int) -> list[Page]:
        """Every visible page edited after the cursor, oldest edit first.

        Notion's search has no "since" filter, so this pages through results
        sorted newest first and stops at the first one at or before the
        cursor. A one-minute overlap is read on purpose: last_edited_time has
        minute granularity, so a page edited twice inside the watermark's
        minute would otherwise never be seen again. The content hash makes
        the re-read of that overlap cost one lookup.
        """
        floor = max(0, cursor_ms - 60_000)
        collected: list[Page] = []
        seen: set[str] = set()
        cursors: set[str] = set()
        cursor: str | None = None

        for index in itertools.count():
            body_json: dict[str, Any] = {
                "filter": {"property": "object", "value": "page"},
                "sort": {"timestamp": "last_edited_time", "direction": "descending"},
                "page_size": PAGE_SIZE,
            }
            if cursor:
                body_json["start_cursor"] = cursor
            body = self._request("POST", "search", json=body_json)
            results = body.get("results")
            if not isinstance(results, list):
                raise NotionError("search returned no 'results' array")

            exhausted = False
            for entry in results:
                if not isinstance(entry, dict):
                    continue
                page = Page.parse(entry)
                if page is None or page.id in seen:
                    continue
                if page.last_edited_ms <= floor:
                    exhausted = True
                    break
                seen.add(page.id)
                collected.append(page)

            if exhausted or not body.get("has_more"):
                break
            cursor = _next_cursor(body, cursors, f"search at page {index}")

        collected.sort(key=lambda page: (page.last_edited_ms, page.id))

        return collected

    def get_page(self, page_id: str) -> Page:
        """One page in full: its properties and its freshest timestamps."""
        page = Page.parse(self._request("GET", f"pages/{page_id}"))
        if page is None:
            raise NotionError(f"page {page_id} came back unparseable")
        return page

    def parent_title(self, parent_type: str, parent_id: str) -> str:
        """The name of a page's parent, for the provenance header.

        Never raises, except for a shutdown: a parent that cannot be read
        costs the header a nicer label and nothing else.
        """
        try:
            if parent_type == "page_id":
                return self.get_page(parent_id).title
            if parent_type == "database_id":
                body = self._request("GET", f"databases/{parent_id}")
                return plain_text(body.get("title")).strip()
        except NotionStopped:
            raise
        except Exception as err:
            log.info("could not read parent %s %s: %s", parent_type, parent_id, err)
        return ""

    # ------------------------------------------------------------------ blocks

    def block_children(self, block_id: str) -> list[dict[str, Any]]:
        """One level of a block's children, every pagination page read."""
        return self._paginate("GET", f"blocks/{block_id}/children")

    def render_page(self, page_id: str) -> RenderedPage:
        """The page's body as markdown, and the files it carries."""
        return render_page(self.block_children, page_id)

    def get_block(self, block_id: str) -> dict[str, Any]:
        """Re-read a file block to get a fresh signed download URL."""
        return self._request("GET", f"blocks/{block_id}")

    # ---------------------------------------------------------------- comments

    def comments_for(self, page_id: str) -> list[NotionComment]:
        """Every open comment thread parented to the page, oldest first.

        Threads anchored inline to individual blocks are not returned by this
        endpoint and finding them costs one request per block, so they are
        out of scope by design. Resolved threads drop out of the response,
        which the whole-thread hash turns into an ordinary replace. A page of
        the thread that fails raises rather than returning what was read so
        far.
        """
        raw = self._paginate("GET", "comments", params={"block_id": page_id})
        comments = [c for entry in raw if (c := NotionComment.parse(entry)) is not None]
        comments.sort(key=lambda comment: (comment.created_ms, comment.id))
        return comments

    # ------------------------------------------------------------------- users

    def user_name(self, user_id: str) -> str:
        """A user's display name, or "" when it cannot be read."""
        if not user_id:
            return ""
        try:
            body = self._request("GET", f"users/{user_id}")
        except NotionStopped:
            raise
        except Exception as err:
            log.info("could not read user %s: %s", user_id, err)
            return ""
        name = body.get("name")
        return name.strip() if isinstance(name, str) else ""

    # --------------------------------------------------------------- downloads

    def download_block_file(self, block_id: str, *, max_bytes: int | None = None) -> bytes:
        """Resolve the signed URL again on every download attempt."""
        def fresh_url() -> str:
            payload = self.get_block(block_id)
            details = payload.get(payload.get("type", ""), {})
            hosted = details.get("file", {}) if isinstance(details, dict) else {}
            url = hosted.get("url") if isinstance(hosted, dict) else None
            if not isinstance(url, str) or not url.strip():
                raise NotionError(f"blocks/{block_id}: no download URL")
            return url.strip()
        return self.download_file(fresh_url, max_bytes=max_bytes)

    def download_file(self, url: str | Callable[[], str], *, max_bytes: int | None = None) -> bytes:
        """The bytes behind one signed file URL, streamed with a hard ceiling.

        No Authorization header: a separate bare client is used, so the
        integration token cannot reach S3 or any other host a file block
        points at. Over the ceiling raises FileTooLarge, which the poll counts
        as a skip that keeps the last indexed version.
        """
        ceiling = max_bytes if max_bytes is not None else config.MAX_ATTACHMENT_BYTES

        def attempt() -> bytes:
            self._pacer.wait(self._stop)
            address = url() if callable(url) else url
            with httpx.Client(timeout=config.DOWNLOAD_TIMEOUT_SECONDS, follow_redirects=True) as bare:
                with bare.stream("GET", address) as response:
                    if response.is_error:
                        # Keep the signed URL out of the shared retry logger.
                        raise httpx.HTTPStatusError(
                            f"file download HTTP {response.status_code}",
                            request=response.request, response=response,
                        )
                    buffer = bytearray()
                    for block in response.iter_bytes(64 * 1024):
                        if self._stop is not None and self._stop.is_set():
                            raise NotionStopped("stopped during file download")
                        buffer.extend(block)
                        if ceiling and len(buffer) > ceiling:
                            raise FileTooLarge(f"file exceeded {ceiling} bytes mid-download")
            return bytes(buffer)

        def retryable(err: BaseException) -> bool:
            if isinstance(err, NotionError):
                return False
            if callable(url) and isinstance(err, httpx.HTTPStatusError) and err.response.status_code == 403:
                return True  # A refreshed signature can recover an expired URL.
            return is_transient_httpx(err)

        return with_retries(attempt, description="download file", should_retry=retryable)
