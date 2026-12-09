"""Read-only ClickUp REST client.

Read-only on purpose. This connector exists to bring documents in; nothing here
can write to a task, and adding a write path should be a deliberate decision
rather than an accident of having a client to hand.

Three behaviours are worth knowing about before changing anything:

Requests are paced. ClickUp allows roughly 100 a minute per token, and a
workspace-wide poll plus a per-task call each burns one. Going over does not
degrade, it 429s, so the pacing is here rather than left to the retry to absorb.

429 is obeyed, not just retried. ClickUp's rate-limit page documents
X-RateLimit-Reset, a Unix timestamp, and not Retry-After (checked 2026-09-13), so
both are read, Retry-After first. Waiting for the reset is faster than an
exponential backoff that guesses shorter and gets refused again.

Attachment URLs are signed and short-lived, so `download_attachment` re-reads the
task on every attempt rather than reusing the URL it was given. Retrying a link
that has already been spent fails identically every time. The token goes only to
ClickUp's own hosts: a file added through a cloud picker sits on the attachment
list with its provider's URL, and the token is a credential for the whole
workspace.
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from clickup import config
from clickup.model import Attachment, Comment, Task
from ingestion_pipeline.retry import is_transient_httpx, with_retries

log = logging.getLogger(__name__)

PAGE_SIZE = 100
# ClickUp's fixed page for a task's comments: the 25 newest, then older ones by
# `start` and `start_id` (API reference, checked 2026-09-13).
COMMENT_PAGE_SIZE = 25


class ClickUpError(RuntimeError):
    """The API answered, but not with something usable."""


class AttachmentGone(ClickUpError):
    """The attachment is no longer on the task. Not a transient failure."""


class AttachmentTooLarge(ClickUpError):
    """The streamed bytes passed the ceiling. The same file will do it again."""


class ClickUpStopped(ClickUpError):
    """The caller asked to stop while a request was waiting its turn.

    A 429 can ask for a minute, and a shutdown should not have to sit through
    it: the poll runs on a worker thread nothing else can interrupt.
    """


class _Pacer:
    """Smallest possible rate limiter: a minimum gap between requests."""

    def __init__(self, per_minute: int):
        # 0 is no pacing at all, not a sixty second gap.
        self._min_interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self, stop: threading.Event | None = None) -> None:
        if self._min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next_allowed - now
            self._next_allowed = max(now, self._next_allowed) + self._min_interval

        if delay > 0:
            _pause(delay, stop)


def _pause(seconds: float, stop: threading.Event | None) -> None:
    """Sleep, unless asked to stop first, which raises ClickUpStopped."""
    if stop is None:
        time.sleep(seconds)
    elif stop.wait(seconds):
        raise ClickUpStopped("stopped while waiting to call ClickUp")


def _older_than(page: list[Any], task_id: str) -> dict[str, Any]:
    """The cursor for the comments before this page: its oldest comment.

    Pages come newest first, so that is normally the last entry, but the date
    decides rather than the position.
    """
    dated = [
        (int(entry["date"]), str(entry["id"]))
        for entry in page
        if isinstance(entry, dict)
        and entry.get("id")
        and str(entry.get("date") or "").isdigit()
    ]
    if not dated:
        raise ClickUpError(f"comments for {task_id} carry no date to page past")
    date, identifier = min(dated)
    return {"start": date, "start_id": identifier}


class ClickUpClient:
    """Everything this connector asks of ClickUp."""

    def __init__(
        self,
        token: str | None = None,
        team_id: str | None = None,
        *,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        per_minute: int | None = None,
        stop: threading.Event | None = None,
    ):
        # Set when the process is shutting down. Every wait here ends on it.
        self._stop = stop
        self._token = token if token is not None else config.TOKEN
        self._team_id = team_id if team_id is not None else config.TEAM_ID
        self._base = (base_url or config.API_BASE).rstrip("/")
        # Docs exist only in ClickUp's v3 API; everything else is v2.
        self._base_v3 = self._base[:-3] + "/v3" if self._base.endswith("/v2") else self._base
        self._pacer = _Pacer(
            config.MAX_REQUESTS_PER_MINUTE if per_minute is None else per_minute
        )
        self._owns_client = client is None
        # ClickUp takes the raw token in Authorization. A Bearer prefix is
        # rejected, which reads as a bad token rather than a bad header.
        self._client = client or httpx.Client(
            headers={"Authorization": self._token, "Accept": "application/json"},
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            follow_redirects=True,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "ClickUpClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ---------------------------------------------------------------- requests

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        base: str | None = None,
        allow_list: bool = False,
    ) -> Any:
        url = f"{base or self._base}/{path.lstrip('/')}"

        def attempt() -> dict[str, Any]:
            self._pacer.wait(self._stop)
            response = self._client.get(url, params=params)

            if response.status_code == 429:
                # Honour the server's own number. with_retries will call this
                # again; sleeping here means it does so after the window rather
                # than into the middle of it.
                self._sleep_for_retry_after(response)

            response.raise_for_status()

            try:
                body = response.json()
            except ValueError as err:
                raise ClickUpError(f"{url} returned non-JSON: {err}") from err

            if not isinstance(body, dict) and not (allow_list and isinstance(body, list)):
                raise ClickUpError(f"{url} returned {type(body).__name__}, expected an object")

            return body

        return with_retries(
            attempt, description=f"GET {path}", should_retry=is_transient_httpx
        )

    def _sleep_for_retry_after(self, response: httpx.Response, cap: float = 120.0) -> None:
        delay, source = 5.0, "no reset header"
        try:
            delay, source = min(float(response.headers.get("retry-after", "")), cap), "Retry-After"
        except ValueError:
            try:
                reset = float(response.headers.get("x-ratelimit-reset", ""))
            except ValueError:
                pass
            else:
                # Documented only as a Unix timestamp. A value this large is in
                # milliseconds, and read as seconds it would pin every wait at
                # the cap.
                if reset > 1e11:
                    reset /= 1000
                # At least a second: a reset already past, or a clock a little
                # ahead of ClickUp's, still needs the window to turn over.
                delay = min(max(reset - time.time(), 1.0), cap)
                source = "X-RateLimit-Reset"

        log.warning("rate limited by ClickUp, waiting %.0fs (%s)", delay, source)
        _pause(max(0.0, delay), self._stop)

    # -------------------------------------------------------------------- docs

    def list_docs(self) -> list[dict[str, Any]]:
        """Every live Doc in the workspace: id, name, parent and dates, no pages.

        Paged by cursor until ClickUp sends an empty one. A page that fails
        raises, and so does a cursor that comes back unchanged, so the caller
        never takes part of the workspace for all of it and marks the rest
        removed. Deleted and archived Docs are left out.
        """
        if not self._team_id:
            raise ClickUpError("CLICKUP_TEAM_ID is not set")

        docs: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor = ""
        while True:
            params: dict[str, Any] = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            body = self._get(f"workspaces/{self._team_id}/docs", params, base=self._base_v3)
            raw = body.get("docs")
            if not isinstance(raw, list):
                raise ClickUpError("the doc listing had no 'docs' array")
            docs.extend(
                doc for doc in raw
                if isinstance(doc, dict) and doc.get("id")
                and not doc.get("deleted") and not doc.get("archived")
            )
            cursor = str(body.get("next_cursor") or "")
            if not cursor:
                return docs
            if cursor in seen:
                raise ClickUpError("the doc listing sent the same cursor twice")
            seen.add(cursor)

    def doc_markdown(self, doc_id: str) -> str:
        """Every page of one Doc as Markdown, in order, nested pages included.

        ClickUp answers 403 for a Doc that does not exist as well as for one
        the token cannot see, so the caller cannot tell the two apart either.
        """
        if not self._team_id:
            raise ClickUpError("CLICKUP_TEAM_ID is not set")

        body = self._get(
            f"workspaces/{self._team_id}/docs/{doc_id}/pages",
            {"content_format": "text/md", "max_page_depth": -1},
            base=self._base_v3,
            allow_list=True,
        )
        parts: list[str] = []

        def walk(pages: Any, depth: int) -> None:
            for page in pages if isinstance(pages, list) else []:
                if not isinstance(page, dict) or page.get("deleted") or page.get("archived"):
                    continue
                name = str(page.get("name") or "").strip()
                content = str(page.get("content") or "").strip()
                # A page's own text usually opens with its title as a heading.
                if name and not content.startswith("#"):
                    parts.append(f"{'#' * min(depth + 1, 6)} {name}")
                if content:
                    parts.append(content)
                walk(page.get("pages"), depth + 1)

        walk(body if isinstance(body, list) else body.get("pages"), 0)
        return "\n\n".join(parts)

    # ------------------------------------------------------------------- tasks

    def finished_tasks_since(
        self,
        cursor_ms: int,
        *,
        limit: int | None = None,
        keep: Callable[[Task], bool] | None = None,
    ) -> list[Task]:
        """Tasks updated after `cursor_ms` that have reached a terminal status.

        `keep` admits an unfinished task the caller still wants to see. The
        poll uses it for a task that has left a finished status while the
        index holds what it produced: the listing would otherwise never
        surface it again, and its report would stay retrievable and citable
        for work that was reopened.

        Ordered oldest first. That ordering is what lets the caller keep a safe
        watermark: it can advance the cursor to the last task it fully finished
        and know that everything before it is durably indexed.

        The status filter is applied here rather than by the API because a status
        filter has to be sent by name and names are configured per list. The same
        workspace had `Closed`, `done` and `approved` meaning finished in
        different lists, so asking the API for one of them silently drops the
        others.

        Pages until a short one, with no page count, by the ruling that counts
        per poll are unbounded: a fixed count ended a `--full` backfill at
        10,000 listed tasks of every status and said nothing. The paging also
        ends on `limit`, on shutdown (`_get` raises ClickUpStopped), or with an
        error when a full page lists nothing new, which is an API ignoring the
        page number. An error rather than a stop, so the cursor stays where it
        was instead of passing tasks the listing never reached.
        """
        if not self._team_id:
            raise ClickUpError("CLICKUP_TEAM_ID is not set")

        collected: list[Task] = []
        seen: set[str] = set()
        # Every id the listing has carried, parseable or not. Progress is judged
        # on these: a full page of entries Task.parse refuses is still progress.
        listed: set[str] = set()

        for page in itertools.count():
            body = self._get(
                f"team/{self._team_id}/task",
                {
                    "date_updated_gt": cursor_ms,
                    "include_closed": "true",
                    "subtasks": "true",
                    "order_by": "updated",
                    "reverse": "false",
                    "page": page,
                },
            )

            raw_tasks = body.get("tasks")
            if not isinstance(raw_tasks, list):
                raise ClickUpError("task list response had no 'tasks' array")

            new_ids = 0
            for entry in raw_tasks:
                if not isinstance(entry, dict):
                    continue

                raw_id = str(entry.get("id") or "")
                if raw_id and raw_id not in listed:
                    listed.add(raw_id)
                    new_ids += 1

                task = Task.parse(entry)
                if task is None or task.id in seen:
                    continue

                seen.add(task.id)
                if task.is_indexable or (keep is not None and keep(task)):
                    collected.append(task)

            if len(raw_tasks) < PAGE_SIZE:
                break

            if not new_ids:
                raise ClickUpError(
                    f"task listing did not advance at page {page}: a full page "
                    f"listed only tasks already seen ({len(listed)} so far)"
                )

            if limit and len(collected) >= limit:
                break

        collected.sort(key=lambda task: (task.date_updated, task.id))

        if limit and len(collected) > limit:
            dropped = len(collected) - limit
            log.info(
                "%d finished task(s) held back for the next poll (cap is %d)",
                dropped,
                limit,
            )
            collected = collected[:limit]

        return collected

    def get_task(self, task_id: str) -> Task:
        """One task in full: its attachments and its markdown description.

        The markdown has to be asked for. Without it ClickUp sends only the
        flattened text, which drops a link pasted as a bookmark card entirely
        and loses the headings a description is indexed under. Checked against
        the live API on 2026-09-07: a card's URL was in `markdown_description`
        and nowhere in `text_content`.
        """
        task = Task.parse(
            self._get(f"task/{task_id}", {"include_markdown_description": "true"})
        )
        if task is None:
            raise ClickUpError(f"task {task_id} came back unparseable")
        return task

    # ---------------------------------------------------------------- comments

    def comments_for(self, task_id: str) -> list[Comment]:
        """Every comment on one task, oldest first, replies included.

        Replies are fetched only for threads that have them, so a task whose
        comments are all top-level costs one request per page of 25. A reply is a
        comment somebody wrote on this task and can carry the same detail as the
        thread it hangs off, so dropping them would lose exactly the kind of
        aside this table exists to keep.

        A replies read that fails raises, like the top-level read: a thread
        missing its replies would be indexed and diffed as though they had been
        deleted. The thread is then unreadable for this pass and keeps its last
        indexed version.

        The top level is paged: ClickUp returns the 25 newest comments and
        nothing older unless asked with `start` and `start_id` (API reference,
        checked 2026-09-13), so one request per 25. A thread read without its
        older comments would be indexed and diffed as though they had been
        deleted, so a page that fails raises rather than returning what was
        read so far, and so does a full page that adds nothing new, which is
        the API ignoring the cursor.
        """
        entries: dict[str, dict[str, Any]] = {}
        params: dict[str, Any] | None = None

        for page in itertools.count():
            body = self._get(f"task/{task_id}/comment", params)
            raw = body.get("comments")
            if not isinstance(raw, list):
                raise ClickUpError(f"comments for {task_id} came back without a list")

            # Keyed on id: whether ClickUp repeats the boundary comment on the
            # next page is not documented, and a repeat must not be kept twice.
            new_ids = 0
            for entry in raw:
                if isinstance(entry, dict):
                    identifier = str(entry.get("id") or "")
                    if identifier and identifier not in entries:
                        entries[identifier] = entry
                        new_ids += 1

            if len(raw) < COMMENT_PAGE_SIZE:
                break
            if not new_ids:
                raise ClickUpError(
                    f"comments for {task_id} did not advance at page {page}"
                )
            params = _older_than(raw, task_id)

        comments: list[Comment] = []

        for entry in entries.values():
            comment = Comment.parse(entry)
            if comment is None:
                continue

            comments.append(comment)

            if comment.reply_count > 0:
                comments.extend(self._replies_to(comment))

        comments.sort(key=lambda c: (c.posted_at, c.id))
        return comments

    def _replies_to(self, comment: Comment) -> list[Comment]:
        # Raises like the top-level read. A thread saved without its replies
        # was diffed as though they had been deleted, which rewrote the thread,
        # marked their links removed and pruned files linked only from them
        # (FR-25). Unreadable keeps the last indexed version instead.
        body = self._get(f"comment/{comment.id}/reply")
        raw = body.get("comments")
        if not isinstance(raw, list):
            raise ClickUpError(f"replies to comment {comment.id} came back without a list")

        return [
            reply
            for entry in raw
            if isinstance(entry, dict)
            and (reply := Comment.parse(entry, parent_comment_id=comment.id)) is not None
        ]

    # ------------------------------------------------------------- attachments

    def _is_clickup_host(self, url: str) -> bool:
        """Whether a URL is one of ClickUp's own hosts, the only ones the token
        may go to: its uploads, its own domain, and the API this client calls."""
        host = (urlsplit(url).hostname or "").lower()
        api_host = (urlsplit(self._base).hostname or "").lower()
        return (
            host == api_host
            or host == "clickup.com"
            or host.endswith(".clickup.com")
            or host.endswith(".clickup-attachments.com")
        )

    def _fresh_attachment(self, task_id: str, attachment_id: str) -> Attachment:
        task = self.get_task(task_id)

        for attachment in task.attachments:
            if attachment.id == attachment_id:
                if not attachment.url:
                    raise ClickUpError(
                        f"attachment {attachment_id} on {task_id} carries no url"
                    )
                return attachment

        raise AttachmentGone(f"attachment {attachment_id} is no longer on {task_id}")

    def download_attachment(
        self, task_id: str, attachment_id: str, *, max_bytes: int | None = None
    ) -> bytes:
        """The attachment's bytes.

        The download URL is re-read from the task inside every attempt. ClickUp's
        links expire in minutes and are single-use on workspaces with private
        attachments enabled, so retrying the same URL is guaranteed to fail and
        would spend the whole retry budget doing it.
        """
        ceiling = max_bytes if max_bytes is not None else config.MAX_ATTACHMENT_BYTES
        # 0 is no ceiling: read whatever the server sends.

        def attempt() -> bytes:
            attachment = self._fresh_attachment(task_id, attachment_id)

            self._pacer.wait(self._stop)
            request = self._client.build_request(
                "GET", attachment.url, timeout=config.DOWNLOAD_TIMEOUT_SECONDS
            )
            if not self._is_clickup_host(attachment.url):
                # Removed from the built request: a `headers=` argument is
                # merged with the client's defaults and the token still goes.
                # httpx strips it on a cross-origin redirect, never on the
                # first request.
                request.headers.pop("Authorization", None)

            response = self._client.send(request, stream=True)
            try:
                if response.status_code == 429:
                    self._sleep_for_retry_after(response)
                response.raise_for_status()

                # Streamed with a hard ceiling rather than response.content. The
                # size in the metadata is what ClickUp claims, not what the
                # server sends, and an unbounded read on a machine that is also
                # holding a model and an embedder is a real risk.
                buffer = bytearray()
                for block in response.iter_bytes(64 * 1024):
                    buffer.extend(block)
                    if ceiling and len(buffer) > ceiling:
                        raise AttachmentTooLarge(
                            f"attachment {attachment_id} exceeded {ceiling} bytes mid-download"
                        )
            finally:
                response.close()

            return bytes(buffer)

        def retryable(err: BaseException) -> bool:
            # A missing attachment and an oversized one will not change on the
            # next attempt. Only the network failures are worth repeating.
            if isinstance(err, ClickUpError):
                return False
            return is_transient_httpx(err)

        return with_retries(
            attempt,
            description=f"download {attachment_id}",
            should_retry=retryable,
        )
