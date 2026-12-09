"""The Meticulosity gateway, behind the same surface as ClickUpClient.

The team does not hand out ClickUp keys. ClickUp's OAuth has no scopes, so a
token that can read can also delete, and that workspace is live production for
98 colleagues. Instead a service holds a read-only copy and serves it over
HTTP on the tailnet. The key looks like `vault_...`, it is not a ClickUp key,
and `api.clickup.com` rejects it.

This client speaks the gateway's routes and hands back the same `Task` and
`Comment` objects `sync_once` already consumes, so the ingestion pipeline
(chunk, embed, hash-compare, replace, prune) runs unchanged. Nothing about the
ClickUp path is removed: this is a second source, chosen by
`CLICKUP_SOURCE=gateway`.

Five differences from ClickUp's own API drove the design, each measured
against the live gateway on 2026-09-15:

  * **Auth is `Authorization: Bearer vault_...`**, where ClickUp takes the raw
    token and rejects a Bearer prefix.
  * **There is no "changed since" filter.** Paging is `limit` and `offset`
    only, so the watermark cursor has nothing to ride on. The corpus refreshes
    nightly at 02:00, so a full pass with the pipeline's existing hash
    comparison is the honest shape. `finished_tasks_since` still filters on
    `date_updated` so an incremental caller gets what it asks for, but the
    cursor is advisory here rather than a guarantee that nothing was missed.
  * **`limit` above 500 is refused.** Measured 2026-09-15 it returned an
    empty page, silently: not an error, not a clamp, so a backfill would
    report success and index nothing. Re-probed 2026-09-22 it answers HTTP
    422 instead, which this client would surface as an error. Every request
    clamps to PAGE_MAX, which is correct against either behaviour, and the
    clamp is what keeps the silent version from ever mattering again.
  * **The list response carries no `raw`**, only flat fields, and no list or
    folder names. Eligibility can be decided from the flat shape, which keeps
    a sweep at thirteen requests instead of six thousand, but a task that
    survives is fetched in full for its `raw`, its custom fields, and the
    folder name that is the client key.
  * **Replies arrive attached** to each comment, nested, rather than from a
    separate endpoint.

Two things the gateway does not serve at all: attachments and ClickUp Docs.
Both are asked for and neither exists, so `download_attachment` raises
`AttachmentGone` and `list_docs` returns nothing. The code for both paths is
kept, because the fields may yet appear on the mirror.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import threading
from collections.abc import Callable
from typing import Any

import httpx

from clickup import config
from clickup.client import (
    AttachmentGone,
    ClickUpError,
    ClickUpStopped,
)
from clickup.model import Comment, Task, _usernames, folder_label

log = logging.getLogger(__name__)

#: Above this the gateway returns an empty page rather than a clamped one.
PAGE_MAX = 500

DEFAULT_BASE_URL = "https://forge.taile6b72a.ts.net:8443"


def _ms(value: Any) -> int:
    """An epoch-milliseconds or duration field, which the mirror sends as a
    string, an int, or null."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def gateway_key() -> str:
    """The key, under the name the team's setup guide uses.

    `VAULT_GATEWAY_KEY` is what the guide tells everyone to set. `CLICKUP_TOKEN`
    is read as a fallback because that is where this deployment already had it,
    and failing to start over a variable name would be a poor trade.
    """
    for name in ("VAULT_GATEWAY_KEY", "CLICKUP_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


class GatewayClient:
    """Everything this connector asks of the gateway."""

    def __init__(
        self,
        key: str | None = None,
        *,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        stop: threading.Event | None = None,
        overlap_ms: int | None = None,
    ) -> None:
        self._stop = stop
        # How far behind the cursor a listing starts (config.GATEWAY_OVERLAP_HOURS).
        self._overlap_ms = (
            max(0, config.GATEWAY_OVERLAP_HOURS) * 3_600_000 if overlap_ms is None else overlap_ms
        )
        self._key = key if key is not None else gateway_key()
        self._base = (base_url or os.environ.get("VAULT_GATEWAY_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._owns_client = client is None
        # Bearer, unlike ClickUp's raw token. No pacer: the gateway serves from
        # a local database and the guide is explicit that throttling is wrong
        # here ("send requests as fast as you like").
        self._client = client or httpx.Client(
            base_url=self._base,
            headers={
                "Authorization": f"Bearer {self._key}",
                "Accept": "application/json",
            },
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            follow_redirects=True,
        )
        # Filled once per pass. The task payload carries ids but no names, and
        # the folder name is the client key the ingestion guide calls the most
        # reliable identifier in the workspace.
        self._list_names: dict[str, str] = {}
        self._folder_names: dict[str, str] = {}
        self._names_loaded = False

    # ------------------------------------------------------------- lifecycle

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "GatewayClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # -------------------------------------------------------------- requests

    def _check_stop(self) -> None:
        if self._stop is not None and self._stop.is_set():
            raise ClickUpStopped("shutting down")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._check_stop()
        try:
            response = self._client.get(path, params=params)
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as err:
            status = err.response.status_code
            if status in (401, 403):
                raise ClickUpError(
                    f"the gateway refused the key ({status}). "
                    "VAULT_GATEWAY_KEY must be the vault_... key, and this "
                    "machine must be on the tailnet."
                ) from err
            raise ClickUpError(f"gateway {path} returned {status}") from err
        except httpx.HTTPError as err:
            raise ClickUpError(f"gateway {path} unreachable: {err}") from err
        except ValueError as err:
            raise ClickUpError(f"gateway {path} did not return JSON") from err

        if not isinstance(body, dict):
            raise ClickUpError(f"gateway {path} returned {type(body).__name__}, not an object")
        return body

    def health(self) -> dict[str, Any]:
        """Whether the mirror is up, and how old its copy is."""
        return self._get("/health")

    def snapshot_marker(self) -> int | None:
        """Which snapshot the mirror is serving: its `last_sync_at`, or None.

        None whenever it cannot be told, which the poll reads as "poll in
        full": an unknown snapshot must never be mistaken for an unchanged one.
        """
        try:
            value = self.health().get("last_sync_at")
        except ClickUpError as err:
            log.info("gateway: could not read the snapshot marker: %s", err)
            return None
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    # ----------------------------------------------------------------- names

    def _load_names(self) -> None:
        """One id-to-name map for lists and folders, twelve requests for six spaces.

        Done once per client rather than per task: the task payload carries
        `list_id` and `folder_id` and no names, and a page of five hundred
        tasks would otherwise be five hundred lookups for the same handful of
        folders.
        """
        if self._names_loaded:
            return

        spaces = self._get("/api/spaces").get("items") or []
        for space in spaces:
            space_id = str((space or {}).get("id") or "")
            if not space_id:
                continue
            for entry in self._get("/api/folders", {"space_id": space_id}).get("items") or []:
                if isinstance(entry, dict) and entry.get("id"):
                    self._folder_names[str(entry["id"])] = folder_label(
                        entry.get("name"), hidden=entry.get("hidden")
                    )
            for entry in self._get("/api/lists", {"space_id": space_id}).get("items") or []:
                if isinstance(entry, dict) and entry.get("id"):
                    self._list_names[str(entry["id"])] = str(entry.get("name") or "")

        self._names_loaded = True
        log.info(
            "gateway: %d folder(s) and %d list(s) named",
            len(self._folder_names),
            len(self._list_names),
        )

    # ----------------------------------------------------------------- tasks

    def _task_from_listing(self, item: dict[str, Any]) -> Task | None:
        """A Task from the flat list payload, for the eligibility decision only.

        The listing has no `raw`, so this is built by hand rather than through
        `Task.parse`. It carries enough to decide finished, in scope and
        changed; anything that survives is fetched in full.
        """
        identifier = str(item.get("id") or "")
        if not identifier:
            return None

        parent = item.get("parent")
        priority = item.get("priority")
        return Task(
            id=identifier,
            name=str(item.get("name") or identifier),
            url=str(item.get("url") or f"https://app.clickup.com/t/{identifier}"),
            status=str(item.get("status") or ""),
            status_type=str(item.get("status_type") or "").lower(),
            list_id=str(item.get("list_id") or ""),
            list_name=self._list_names.get(str(item.get("list_id") or ""), ""),
            space_id=str(item.get("space_id") or ""),
            folder_name=self._folder_names.get(str(item.get("folder_id") or ""), ""),
            date_updated=int(item.get("date_updated") or 0),
            description=str(item.get("description") or ""),
            parent_id=str(parent) if isinstance(parent, str) else "",
            attachments=(),
            archived=bool(item.get("archived")),
            # The flat listing carries these too (measured 2026-09-22), and a
            # task judged from it should say who did it if anything asks.
            assignees=_usernames(item.get("assignees")),
            priority=str(priority.get("priority") or "") if isinstance(priority, dict) else "",
            date_closed=_ms(item.get("date_closed")),
            time_spent_ms=_ms(item.get("time_spent")),
            time_estimate_ms=_ms(item.get("time_estimate")),
        )

    def finished_tasks_since(
        self,
        cursor_ms: int,
        *,
        limit: int | None = None,
        keep: Callable[[Task], bool] | None = None,
    ) -> list[Task]:
        """Finished tasks updated after `cursor_ms`, oldest first.

        Same contract as the ClickUp client, with one honest difference: the
        gateway has no "changed since" filter, so this pages the whole corpus
        and filters here. That costs thirteen requests against a local
        database, which the guide explicitly says not to throttle.

        The cursor is advisory rather than a safe watermark. Against a nightly
        snapshot the pipeline's hash comparison is what decides work, and a
        task missed by a timestamp is caught by the next full pass.
        """
        self._load_names()

        # Behind the cursor by the overlap, for the edits made while the mirror
        # was crawling (config.GATEWAY_OVERLAP_HOURS). From 0 it is from 0.
        since = max(0, cursor_ms - self._overlap_ms) if cursor_ms > 0 else 0

        collected: list[Task] = []
        seen: set[str] = set()
        offset = 0

        while True:
            self._check_stop()
            body = self._get("/api/tasks", {"limit": PAGE_MAX, "offset": offset})
            items = body.get("items")
            if not isinstance(items, list):
                raise ClickUpError("gateway /api/tasks returned no item list")
            if not items:
                break

            for item in items:
                if not isinstance(item, dict):
                    continue
                task = self._task_from_listing(item)
                if task is None or task.id in seen:
                    continue
                seen.add(task.id)

                if task.date_updated <= since:
                    continue
                if not (task.is_indexable or (keep is not None and keep(task))):
                    continue
                collected.append(task)

            offset += len(items)
            total = body.get("total")
            if isinstance(total, int) and offset >= total:
                break
            if len(items) < PAGE_MAX:
                break

        collected.sort(key=lambda task: (task.date_updated, task.id))

        # The cap applies to tasks past the cursor only. The overlap re-reads
        # at most a day of work behind it, and counting that against the cap
        # could fill every poll with the same overlap window, so the listing
        # never reached a task past the cursor and the cursor never moved.
        overlap = [task for task in collected if task.date_updated <= cursor_ms]
        fresh = [task for task in collected if task.date_updated > cursor_ms]
        if limit and len(fresh) > limit:
            log.info(
                "%d finished task(s) held back for the next pass (cap is %d)",
                len(fresh) - limit,
                limit,
            )
            fresh = fresh[:limit]

        return overlap + fresh

    def get_task(self, task_id: str) -> Task:
        """One task in full, from the gateway's mirror of ClickUp's own object.

        `raw` is ClickUp's task shape, so `Task.parse` reads it unchanged. Two
        gaps are filled here rather than in the parser: the mirror drops
        `markdown_description`, so the flattened text is what there is, and its
        `space` object carries an id with no name.
        """
        self._load_names()
        body = self._get(f"/api/tasks/{task_id}")

        raw = body.get("raw")
        if not isinstance(raw, dict):
            raise ClickUpError(f"task {task_id} came back without its raw object")

        task = Task.parse(raw)
        if task is None:
            raise ClickUpError(f"task {task_id} came back unparseable")

        # The listing knows the names the raw object does not.
        list_name = task.list_name or self._list_names.get(str(body.get("list_id") or ""), "")
        folder_name = task.folder_name or self._folder_names.get(
            str(body.get("folder_id") or ""), ""
        )
        space_id = task.space_id or str(body.get("space_id") or "")

        if (list_name, folder_name, space_id) != (task.list_name, task.folder_name, task.space_id):
            # `replace`, not a rebuild by hand: rebuilding had dropped every
            # custom field once, and would drop each native field added since.
            task = dataclasses.replace(
                task,
                list_id=task.list_id or str(body.get("list_id") or ""),
                list_name=list_name,
                space_id=space_id,
                folder_name=folder_name,
            )

        return task

    def custom_fields(self, task_id: str) -> list[dict[str, Any]]:
        """The task's custom fields, as ClickUp shapes them."""
        body = self._get(f"/api/tasks/{task_id}")
        raw = body.get("raw") or {}
        fields = raw.get("custom_fields") if isinstance(raw, dict) else None
        if not isinstance(fields, list):
            fields = body.get("custom_fields")
        return fields if isinstance(fields, list) else []

    # -------------------------------------------------------------- comments

    def comments_for(self, task_id: str) -> list[Comment]:
        """Every comment on one task, oldest first, replies flattened in.

        The gateway renames what ClickUp sends (`text` for `comment_text`,
        `user_name` for `user.username`) and attaches replies inline instead of
        behind a second endpoint. Each entry is translated back into ClickUp's
        shape so `Comment.parse` stays the one parser, with its defensive
        reading and its link recovery.

        Bots are hidden by the gateway already. The `is_bot` flag is honoured
        too, because the author name our own filter matches on is not the field
        the mirror sends.
        """
        body = self._get(f"/api/tasks/{task_id}/comments")
        items = body.get("items")
        if not isinstance(items, list):
            raise ClickUpError(f"comments for {task_id} came back without a list")

        comments: list[Comment] = []

        def walk(entries: list[Any], parent_id: str = "") -> None:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("is_bot") is True:
                    continue

                translated = {
                    "id": entry.get("id"),
                    "comment_text": entry.get("text") or "",
                    "date": entry.get("date"),
                    "user": {"username": entry.get("user_name") or ""},
                    "reply_count": len(entry.get("replies") or []),
                }
                comment = Comment.parse(translated, parent_comment_id=parent_id)
                if comment is not None:
                    comments.append(comment)

                replies = entry.get("replies")
                if isinstance(replies, list) and replies:
                    # Nested deeper than one level in this corpus, so recursive
                    # rather than a single pass over a reply array.
                    walk(replies, str(entry.get("id") or ""))

        walk(items)
        comments.sort(key=lambda c: (c.posted_at, c.id))
        return comments

    # ----------------------------------------------- what the mirror lacks

    def download_attachment(self, *_args: object, **_kwargs: object) -> bytes:
        """The mirror serves no attachments, so there is nothing to download.

        Raised rather than returned empty: `AttachmentGone` is the pipeline's
        "this file is not there, do not retry", which is exactly true here and
        is already counted as a permanent skip rather than an outage.
        """
        raise AttachmentGone(
            "the gateway serves no attachments; ask for the field on the mirror"
        )

    def list_docs(self) -> list[dict[str, Any]]:
        """No Docs route on the mirror, and the team does not use ClickUp Docs."""
        return []

    def doc_markdown(self, *_args: object, **_kwargs: object) -> str:
        """No Docs route, so a Doc recorded earlier cannot be opened now.

        Stated rather than left to an AttributeError. `/attachment` reads a
        reference table that a ClickUp-sourced deployment may have filled, so
        a Doc row can outlive the switch to the gateway. Without this the
        opener caught the AttributeError, called it transient and told the
        person to try again, which they can do forever.
        """
        raise ClickUpError(
            "the gateway serves no ClickUp Docs; open it in ClickUp directly"
        )
