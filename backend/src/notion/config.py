"""Everything about the Notion connector that a deployment gets to decide.

Read once at import so a misconfiguration fails at startup with a readable
message rather than on the first poll. The same shape as clickup/config.py,
knob for knob where the two sources share a concern, because the two
connectors are meant to be read side by side.
"""

from __future__ import annotations

import os
import re

# The indexed-upload list is shared with ClickUp on purpose: both connectors
# hand downloaded bytes to the same readers, and a format added there should
# not leave this one quietly rejecting it.
from clickup.config import DEFAULT_SUPPORTED_EXTENSIONS
from clickup.config import COLLECTION as CLICKUP_COLLECTION


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be a number, got {raw!r}") from None


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _names(name: str, default: str = "") -> frozenset[str]:
    """A comma-separated, case-insensitive name list. Empty means none."""
    return frozenset(
        part.strip().lower()
        for part in os.environ.get(name, default).split(",")
        if part.strip()
    )


_DASHES = re.compile(r"-")


def normalise_id(value: str) -> str:
    """A Notion id in its one spelling: 32 lowercase hex digits, no dashes."""
    return _DASHES.sub("", (value or "").strip()).lower()


def _ids(name: str) -> frozenset[str]:
    """A comma-separated id list, dashes or not. Empty means the filter is off."""
    return frozenset(
        normalise_id(part) for part in os.environ.get(name, "").split(",") if part.strip()
    )


API_BASE = os.environ.get("NOTION_API_BASE", "https://api.notion.com/v1")

# Sent on every request. Notion versions its API by date and changes shapes
# between versions, so this is pinned rather than floating.
NOTION_VERSION = os.environ.get("NOTION_VERSION", "2022-06-28")

# NOTION_API_ACCESS_TOKEN is accepted as an alias because that is the name the
# integration setup writes into .env.notion.
TOKEN = (
    os.environ.get("NOTION_TOKEN", "").strip()
    or os.environ.get("NOTION_API_ACCESS_TOKEN", "").strip()
)

# The status gate, ClickUp's finished-status rule for pages. A page with no
# status property at all (an ordinary wiki page rather than a database row)
# is always eligible: sharing it with the integration is the decision. A
# database row is eligible only while its status property is named here,
# compared case-insensitively.
#
# `active` is in the default because that is what this company's Notion
# calls a page that is published and current ("Draft", "Needs Revision" and
# "Archived" are the others in the same databases). Narrow it for a
# workspace where `active` means something else.
FINISHED_STATUS_NAMES = _names(
    "NOTION_FINISHED_STATUSES", "done,complete,completed,published,active"
)

# Scope filters accept database IDs. When either list is set, only direct
# database children qualify; nested and standalone pages are excluded.
# With both empty, every page shared with the integration is in scope.
ALLOWED_PARENT_IDS = _ids("NOTION_ALLOWED_PARENT_IDS")

# Databases never read, applied after the allowlist.
BLOCKED_PARENT_IDS = _ids("NOTION_BLOCKED_PARENT_IDS")

# A rendered page shorter than this is not a document. 0 means any non-empty
# page qualifies.
MIN_PAGE_CHARS = _int("NOTION_MIN_PAGE_CHARS", 0)

# Its own collection, in the table ClickUp's task documents live in. The
# table keeps everything from both connectors away from the corpus a plain
# question reads (ADR-004); the collection keeps `/clickup` and `/notion`
# apart from each other.
COLLECTION = os.environ.get("NOTION_COLLECTION", "notion_internal")
if COLLECTION == CLICKUP_COLLECTION:
    raise RuntimeError("NOTION_COLLECTION and CLICKUP_COLLECTION must be distinct")
COMMENT_COLLECTION = os.environ.get("NOTION_COMMENT_COLLECTION", "notion_comments")

# Where the rows are written: keys into load_rows.TABLES, not table names,
# and not configurable. Shared with ClickUp by the ruling that every source
# uses the same tables and the same inventory.
DOCUMENT_TABLE = "docs"
COMMENT_TABLE = "comments"

ORIGIN = "notion"

# The label every Notion document carries unless the page says otherwise.
# `client-confidential` matches the baseline; a page that carries its own
# `sensitivity` (the handout export does, L1_general or L2_internal)
# keeps that instead. Either way it is a filter for the day RBAC arrives
# (FR-28), and nothing reads it yet.
SENSITIVITY = os.environ.get("NOTION_SENSITIVITY", "client-confidential")

# Ceiling on one document's rendered text, in characters: a page body, a
# parsed file, or a comment thread. The number and its reasoning are ClickUp's
# (clickup/config.py, measured 2026-09-07). Over it, the document is skipped,
# warned about and counted, and the previously indexed version is kept. 0 is
# no ceiling.
MAX_DOCUMENT_CHARS = _int("NOTION_MAX_DOCUMENT_CHARS", 500_000)

# Ceiling on one file-block download, in bytes, streamed with a hard stop.
MAX_ATTACHMENT_BYTES = _int("NOTION_MAX_ATTACHMENT_BYTES", 25 * 1024 * 1024)

# Which uploaded formats are parsed into the index. The same list as ClickUp's
# (PDF, Open XML Word, TXT and Markdown). An upload
# outside it is counted in the poll report and not indexed; unlike a ClickUp
# upload it is not referenced either, because a Notion download link expires
# within the hour and `/attachment` has no way to refresh one yet.
SUPPORTED_EXTENSIONS = frozenset(
    part.strip().lstrip(".").lower()
    for part in os.environ.get(
        "NOTION_SUPPORTED_EXTENSIONS", DEFAULT_SUPPORTED_EXTENSIONS
    ).split(",")
    if part.strip()
)

# What a parsed file has to contain to be indexed. 0 means anything non-empty.
MIN_PARSED_CHARS = _int("NOTION_MIN_PARSED_CHARS", 0)

# Comments: one document per page discussion, in the comments table beside
# ClickUp's threads. Off with 0.
COMMENTS_ENABLED = _flag("NOTION_COMMENTS_ENABLED", "1")

# Authors whose comments are noise rather than knowledge. Empty by default:
# Notion has no ClickBot yet, but the knob exists from day one because
# automation shows up eventually. Compared case-insensitively.
IGNORED_COMMENT_AUTHORS = _names("NOTION_IGNORED_COMMENT_AUTHORS")

# A thread shorter than this is not a discussion. 0 means any non-empty one.
MIN_COMMENT_CHARS = _int("NOTION_MIN_COMMENT_CHARS", 0)

# The sweep: how many already-indexed pages one poll re-reads on top of the
# ones its window turned up. In Notion this is how new comments arrive, not a
# safety net: commenting does not move a page's last_edited_time, so the
# window never surfaces a page because somebody commented on it. It also
# catches a link added to a page in the same way. Least-recently-checked
# first; 0 is every indexed page on every poll, ClickUp's default.
RECHECK_PER_POLL = _int("NOTION_RECHECK_PER_POLL", 0)
RECHECK_ENABLED = _flag("NOTION_RECHECK_ENABLED", "1")

# Most documents one poll may remove. 0 is no ceiling. The same alarm as
# ClickUp's (FR-25 in its simplest form): a mistyped allowlist that makes
# every page look ineligible at once should stop and be seen.
MAX_REMOVALS_PER_POLL = _int("NOTION_MAX_REMOVALS_PER_POLL", 0)

# ------------------------------------------------------------------ cleanup

# The poll only ever sees pages the search returns, and a deleted page is
# never returned again, so its documents would sit in the index forever. The
# cleanup sweep is the other half.
CLEANUP_ENABLED = _flag("NOTION_CLEANUP_ENABLED", "1")

# A page must come back gone this many consecutive times, across at least
# this many hours, before anything of its is removed (FR-25). Both
# conditions, never either.
MISSING_RUNS_BEFORE_DELETE = _int("NOTION_MISSING_RUNS_BEFORE_DELETE", 3)
MISSING_HOURS_BEFORE_DELETE = _int("NOTION_MISSING_HOURS_BEFORE_DELETE", 72)

# If one sweep would remove more than this share of the pages it knows
# about, it removes nothing and says so. 0 disables the ceiling.
MAX_DELETE_FRACTION = _float("NOTION_MAX_DELETE_FRACTION", 0.05)

# The sweep runs in the weekend window the corpus refresh and the ClickUp
# cleanup share (REFRESH_DAYS, REFRESH_START_HOUR, REFRESH_END_HOUR), once per
# day of it. `--cleanup` runs it by hand at any time.
CLEANUP_ON_SCHEDULE = _flag("NOTION_CLEANUP_ON_SCHEDULE", "1")
CLEANUP_CURSOR_NAME = os.environ.get("NOTION_CLEANUP_CURSOR_NAME", "notion_cleanup")

# How long a reference marked removed is kept before the sweep forgets it.
# ClickUp's number, for ClickUp's reasons. 0 keeps them forever.
FORGET_REMOVED_AFTER_DAYS = _int("NOTION_FORGET_REMOVED_AFTER_DAYS", 90)

CURSOR_NAME = os.environ.get("NOTION_CURSOR_NAME", "notion")

# The export path (`python -m src.notion --from-export DIR`) keeps its own
# cursor, so ingesting a folder of exported pages never moves the live poll's
# watermark past pages it has not listed.
EXPORT_CURSOR_NAME = os.environ.get("NOTION_EXPORT_CURSOR_NAME", "notion_export")

POLL_INTERVAL_SECONDS = _int("NOTION_POLL_INTERVAL_SECONDS", 900)

REQUEST_TIMEOUT_SECONDS = float(os.environ.get("NOTION_REQUEST_TIMEOUT_SECONDS", "30"))
DOWNLOAD_TIMEOUT_SECONDS = float(
    os.environ.get("NOTION_DOWNLOAD_TIMEOUT_SECONDS", "120")
)

# Optional pacing; counts/rates default to unlimited under the porting baseline.
# Set 150 for conservative pacing. With 0, 429 plus Retry-After still applies.
MAX_REQUESTS_PER_MINUTE = _int("NOTION_MAX_REQUESTS_PER_MINUTE", 0)

# Discovery is unlimited: truncating timestamp ties can stall the cursor.
# Bound expensive rebuilds instead; 0 is unbounded. Checked between pages.
MAX_INGESTS_PER_POLL = _int("NOTION_MAX_INGESTS_PER_POLL", 0)

# Off unless a deployment turns it on, so importing the API does not silently
# start reaching out to a SaaS. Only 1, true, yes or on switches it on.
ENABLED = _flag("NOTION_SYNC_ENABLED", "")


def require_credentials() -> None:
    """Fail loudly, once, rather than 401-ing on every poll."""
    if not TOKEN:
        raise RuntimeError(
            "Notion sync is enabled but NOTION_TOKEN (or NOTION_API_ACCESS_TOKEN) "
            "is not set."
        )
