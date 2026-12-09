"""Everything about this connector that a deployment gets to decide.

Read once at import so a misconfiguration fails at startup with a readable
message rather than on the first poll, at 3am, inside a worker thread.
"""

from __future__ import annotations

import os


# Every MAX_* and *_PER_POLL knob below reads 0 as "no limit". The defaults are
# all 0: nothing is capped unless a deployment says so. Each one was a bound at
# some point and each was removed on request; the reason it existed is left in
# its comment so re-enabling it is a decision rather than an archaeology.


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


def _ids(name: str, default: str = "") -> frozenset[str]:
    """A comma-separated id list. Empty means the filter is off.

    An unset *or empty* variable falls back to `default`, which is the
    difference that matters for a filter protecting data rather than tuning
    it: compose passes `${VAR:-}`, so the variable arrives set-and-empty even
    when nobody configured it, and `os.environ.get(name, default)` would hand
    back "" and quietly switch the filter off. Turning a safety default off is
    therefore deliberate and explicit: the literal value `none`.
    """
    raw = os.environ.get(name, "").strip() or default
    if raw.strip().lower() == "none":
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


API_BASE = os.environ.get("CLICKUP_API_BASE", "https://api.clickup.com/api/v2")

TOKEN = os.environ.get("CLICKUP_TOKEN", "").strip()
TEAM_ID = os.environ.get("CLICKUP_TEAM_ID", "").strip()

# Which ClickUp status *types* mean a task is finished. `closed` is the only one
# that means the same thing in every list this workspace has: `done` covers `qa`,
# `client qa` and `cancelled` in some spaces and the actual finished state in
# others. Widen this only if every list in scope agrees.
FINISHED_STATUS_TYPES = frozenset(
    part.strip().lower()
    for part in os.environ.get("CLICKUP_FINISHED_STATUS_TYPES", "closed").split(",")
    if part.strip()
)

# Specific status *names* that also count as finished, whatever their type. This
# is the precise tool: a list whose terminal state is named `done` can be opted
# in here without also admitting the `cancelled` that shares its type elsewhere.
# Compared case-insensitively.
#
# `done` by default since 2026-09-22, measured against the gateway: in
# Development and Scitecs Operations the terminal state is literally named
# `done` (208 and 88 tasks), while in Agencies and End-Clients the `done` *type*
# is `approved`, `quoted`, `rejected`, `cancelled` and `client qa`, none of
# which is finished work. Matching the name admits the first group and none of
# the second. Set it empty to fall back to `closed` alone.
FINISHED_STATUS_NAMES = frozenset(
    part.strip().lower()
    for part in os.environ.get("CLICKUP_FINISHED_STATUSES", "done").split(",")
    if part.strip()
)


def _names(name: str, default: str = "") -> frozenset[str]:
    """A comma-separated list of names, compared case-insensitively.

    Same fallback rule as `_ids`: set-and-empty means the default, and the
    literal `none` is the deliberate way to switch a safety default off.
    """
    raw = os.environ.get(name, "").strip() or default
    if raw.strip().lower() == "none":
        return frozenset()
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())

# Which lists produce documents worth indexing. Empty means every list, which is
# almost never what you want: admin and time-tracking lists ("Meetings &
# Communication", "Project Administration", "Billing & Reporting") close
# constantly, carry no knowledge, and repeat across every client, so they arrive
# in retrieval as a wall of near-identical chunks competing with real answers.
ALLOWED_LIST_IDS = _ids("CLICKUP_ALLOWED_LIST_IDS")

# Lists never to read, applied after the allowlist. Useful when the allowlist is
# off and you only need to carve out a handful.
BLOCKED_LIST_IDS = _ids("CLICKUP_BLOCKED_LIST_IDS")

# Lists never to read, by exact name, whatever client folder they sit in. An id
# list cannot express "the Admin list of every client": there are 40 of them
# in the workspace, one per client folder, and a new client gets a new one the
# day they are onboarded. The ingestion guide says to skip Admin lists (they
# hold the relationship: contacts, credentials, notes) and the one-off
# `Imported from Spreadsheet` bulk import (266 tasks, no narrative). Matched on
# the whole name, case-insensitively; `none` switches the rule off.
DEFAULT_BLOCKED_LIST_NAMES = "Admin,Imported from Spreadsheet"

BLOCKED_LIST_NAMES = _names("CLICKUP_BLOCKED_LIST_NAMES", DEFAULT_BLOCKED_LIST_NAMES)

# Spaces never to read, whatever their lists say. A list blocker has to name
# every list, so a ninth list added to a forbidden space starts being ingested
# the day somebody creates it. Whole categories of data are forbidden at the
# space level (colleagues' HR and personal records, billing), and the rule
# should not depend on somebody remembering to extend a list of ids.
#
# Defaulted in code, not left to deployment. The ingestion guide's own table
# marks the Operations space "Do not ingest" outright, and section 7 lists
# `Operations / People & Culture`, `Operations / Time Management` and
# `Operations / Billing` as never to ingest, "out of scope permanently, not
# just for v1". A rule that strong must not depend on an environment variable
# somebody forgot: the value was in `.env.example` and not in the real `.env`,
# so every poll that did not pass it by hand was reading colleagues' HR and
# billing data. `CLICKUP_BLOCKED_SPACE_IDS=none` is the deliberate override.
DEFAULT_BLOCKED_SPACE_IDS = "54026097"  # Operations

BLOCKED_SPACE_IDS = _ids("CLICKUP_BLOCKED_SPACE_IDS", DEFAULT_BLOCKED_SPACE_IDS)

# Spaces whose tasks are reference material rather than delivered work. The
# ingestion guide asks for Templates "clearly labelled as boilerplate rather
# than as delivered work": 186 tasks of gameplans, SOPs and training that read
# exactly like real engagements once they are chunked. 60294245 is Templates in
# the Meticulosity workspace. `none` switches the labelling off.
DEFAULT_TEMPLATE_SPACE_IDS = "60294245"  # Templates

TEMPLATE_SPACE_IDS = _ids("CLICKUP_TEMPLATE_SPACE_IDS", DEFAULT_TEMPLATE_SPACE_IDS)

# What a template is labelled as, against SENSITIVITY for everything else.
BOILERPLATE_SENSITIVITY = "boilerplate"

# Spaces whose tasks are indexed whatever their status. A template never
# closes: 1,196 of the 1,309 Templates tasks are `open`, because they are the
# thing copied, not work done. The finished-only rule exists to keep work in
# progress out of the corpus, and reference material is never in progress.
# Defaults to the template spaces; `none` makes them finished-only like
# everything else.
REFERENCE_SPACE_IDS = _ids("CLICKUP_REFERENCE_SPACE_IDS", DEFAULT_TEMPLATE_SPACE_IDS)

# Spaces whose tasks are labelled `restricted` rather than the ordinary
# client-confidential. The ingestion guide puts Scitecs Operations, a private
# space, in the ingest column with a handle-with-care note; the gateway itself
# flags it `private`. Nothing is gated on the label yet (FR-28): it is the
# field a future RBAC filter reads, so the distinction survives ingestion.
DEFAULT_RESTRICTED_SPACE_IDS = "90113843989"  # Scitecs Operations

RESTRICTED_SPACE_IDS = _ids("CLICKUP_RESTRICTED_SPACE_IDS", DEFAULT_RESTRICTED_SPACE_IDS)

RESTRICTED_SENSITIVITY = "restricted"

# The lowest evidence tier a comment thread may have and still be indexed.
# The ingestion guide's section 6 wants every submission thread classified
# high, medium or low on whether it proves what it claims, and says a low one
# must never become a "best practice" in the corpus. `clickup.quality` scores
# each thread by rule (there is no model on this machine to judge it). `low`,
# the default, indexes every tier and labels it in the header and metadata,
# so the writer presents a low-tier claim as unverified (ruled 2026-09-22);
# `medium` or `high` drops the tiers below it from the index instead.
EVIDENCE_TIERS = ("low", "medium", "high")

MIN_EVIDENCE_TIER = os.environ.get("CLICKUP_MIN_EVIDENCE_TIER", "low").strip().lower() or "low"
if MIN_EVIDENCE_TIER not in EVIDENCE_TIERS:
    raise RuntimeError(
        f"CLICKUP_MIN_EVIDENCE_TIER must be one of {', '.join(EVIDENCE_TIERS)}, "
        f"got {MIN_EVIDENCE_TIER!r}"
    )

# A task whose description is shorter than this and which has no attachment is
# not a document. 0 means any non-empty description qualifies. When it was 500
# it caught the recurring admin buckets ("Meetings & Communication", "Project
# Administration") that survive the list filter; with it off, those are indexed
# too.
MIN_DESCRIPTION_CHARS = _int("CLICKUP_MIN_DESCRIPTION_CHARS", 0)

# Where a task's comments are indexed. Its own table and its own collection: a
# comment is metadata about the work, not the work, and `/work` is how somebody
# asks for it. See db/comments.sql.
COMMENT_COLLECTION = os.environ.get("CLICKUP_COMMENT_COLLECTION", "clickup_comments")

# How many already-indexed threads a poll re-reads, on top of the ones its window
# turned up.
#
# Posting a comment moves the task's `date_updated`, so a new remark always
# lands in the window. Editing or deleting one does not: verified against the
# live API, both left the timestamp untouched. Without a sweep, a comment
# corrected or withdrawn after the fact would stay answerable until something
# else happened to that task.
#
# Least-recently-checked first. 0 is every indexed thread on every poll, which
# is a request per page of each thread, plus one per comment with replies,
# every poll, against ClickUp's ~100/minute allowance;
# a bounded value spreads that over several polls instead.
COMMENT_RECHECK_PER_POLL = _int("CLICKUP_COMMENT_RECHECK_PER_POLL", 0)

# The sweep's on/off switch, separate from its size, since 0 above now means
# "every indexed thread, every poll" rather than off.
COMMENT_RECHECK_ENABLED = os.environ.get(
    "CLICKUP_COMMENT_RECHECK_ENABLED", "1"
).strip().lower() in {"1", "true", "yes", "on"}

# Authors whose comments are workflow noise rather than knowledge. ClickBot
# posts "DAILY PROGRESS UPDATE NEEDED", "this task is overdue" and "ready for
# QA"; in a 29-thread sample of real submissions it was 191 of 512 comments.
# Indexed, those match on `review`, `update` and `task`, which is most of what
# anybody types, and crowd real answers out of the top results.
#
# Matched case-insensitively against the comment author. Comma separated.
IGNORED_COMMENT_AUTHORS = frozenset(
    part.strip().lower()
    for part in os.environ.get("CLICKUP_IGNORED_COMMENT_AUTHORS", "ClickBot").split(",")
    if part.strip()
)

# A thread shorter than this is not a discussion. 0 means any non-empty thread
# qualifies, including a lone "done" or a bare link.
MIN_COMMENT_CHARS = _int("CLICKUP_MIN_COMMENT_CHARS", 0)

# Comments are read for every task the poll looks at, not only the ones whose
# own text changed, because a task can be commented on for weeks without its
# description moving. Set to 0 to turn comment ingestion off entirely.
COMMENTS_ENABLED = os.environ.get(
    "CLICKUP_COMMENTS_ENABLED", "1"
).strip().lower() in {"1", "true", "yes", "on"}

# Ceiling on one attachment download, in bytes. 25 MB by default: a download
# is read into memory on the machine that is also holding the model, and
# nothing a consultant would call a report is bigger. A file over it is
# skipped, warned about, and counted in the poll report. 0 is no ceiling.
MAX_ATTACHMENT_BYTES = _int("CLICKUP_MAX_ATTACHMENT_BYTES", 25 * 1024 * 1024)

# Ceiling on one document's parsed text, in characters: a description, an
# uploaded file, or a task's comment thread. The cost that matters is
# embedding, and it is linear in text. Measured on 2026-09-07 on the Intel
# development Mac, qwen3-embedding:4b on the CPU: about 3 s per 1,000
# characters, so 100,000 characters is roughly 100 chunks and five minutes.
# 500,000 characters is about 150 pages of prose, 25 minutes here and a few
# on Apple silicon. The 5.6 MB text file that got through before this
# existed was 6,971 chunks and hours. A document over it is skipped, warned
# about, and counted. 0 is no ceiling. Counts (tasks, documents, threads per
# poll) stay unbounded on purpose; only sizes are capped.
MAX_DOCUMENT_CHARS = _int("CLICKUP_MAX_DOCUMENT_CHARS", 500_000)

# Which of the formats documents.DocumentParser can read this connector will
# accept. The parser also reads xlsx now, and it is left out here on purpose:
# a spreadsheet chunked as prose is mostly numbers with their headers stripped
# away, and whether one belongs in the corpus is a content decision nobody has
# made. Add it to CLICKUP_SUPPORTED_EXTENSIONS when they do. The PRD scoped
# reports to PDF and DOCX (FR-17) and that narrower list is one env var away.
# Ruled on 2026-09-08: a PDF, a Word file in any of its Open XML extensions,
# or a TXT is indexed. Every other upload is recorded in the reference table
# instead and opened on demand by `/attachment`, which reads far more formats
# than this list (readers.supported_extensions). These three are what a
# consultant's question is answered from: prose somebody wrote. A spreadsheet,
# a deck, a screenshot or an export is evidence to open, not prose to retrieve,
# and chunking one as prose fills the index with rows that match nothing.
# It also matches FR-17, which scopes reports to PDF and DOCX.
#
# Every Open XML Word extension is here, not only .docx: a macro-enabled
# document and a template are the same package (readers.WORD_EXTENSIONS). Word
# 97-2003 .doc, .rtf and .odt are different formats with no reader here, so
# they take the reference path with everything else.
# Custom fields never rendered into the page or the metadata, by name,
# compared case-insensitively and ignoring punctuation ("Requester Email" and
# "requesteremail" are the same field here).
#
# `Access & Credentials` is refused in code (clickup/fields.NEVER_RENDER) and
# needs no entry: it holds client portal logins, which the ingestion guide puts
# permanently out of scope. This list is for fields a deployment would rather
# not index, such as staff contact details that would otherwise travel to the
# writer on every answer built from the document.
# Where tasks are read from.
#
#   clickup   ClickUp's own API with a ClickUp token (CLICKUP_TOKEN).
#   gateway   the Meticulosity read-only mirror over the tailnet, with a
#             vault_... key (VAULT_GATEWAY_KEY). ClickUp hands out no
#             read-only tokens, so the team runs a service that physically
#             cannot write, and that is what a deployment talks to.
#
# Both produce the same Task and Comment objects, so the ingestion pipeline is
# unchanged either way. Neither path is removed by choosing the other.
SOURCE = os.environ.get("CLICKUP_SOURCE", "clickup").strip().lower()

FIELD_DENYLIST = frozenset(
    "".join(ch for ch in part.lower() if ch.isalnum())
    for part in os.environ.get("CLICKUP_FIELD_DENYLIST", "Requester Email").split(",")
    if part.strip()
)

DEFAULT_SUPPORTED_EXTENSIONS = "pdf,docx,docm,dotx,dotm,txt,md"
SUPPORTED_EXTENSIONS = frozenset(
    part.strip().lstrip(".").lower()
    for part in os.environ.get(
        "CLICKUP_SUPPORTED_EXTENSIONS", DEFAULT_SUPPORTED_EXTENSIONS
    ).split(",")
    if part.strip()
)

# Google Docs, Slides and Drive files a task links to, in its description or
# a comment, are fetched at poll time and indexed like uploads when they are
# shared with anyone who has the link. A private one is skipped and counted,
# and stays openable through /attachment the day it is shared. Sheets stay
# references only, for the reason xlsx uploads are not ingested. Off, links
# are referenced and never fetched by the poll, which was the ruling before
# 2026-09-07.
INGEST_GOOGLE_FILES = os.environ.get("CLICKUP_INGEST_GOOGLE_DOCS", "1").strip().lower() in {
    "1", "true", "yes", "on"
}
GOOGLE_INGEST_PROVIDERS = frozenset({"google_docs", "google_slides", "google_drive"})

# What a parsed attachment has to contain to be indexed. 0 means anything
# non-empty. When it was 200 it turned away scanned PDFs with no text layer,
# which parse without error and yield nothing.
MIN_PARSED_CHARS = _int("CLICKUP_MIN_PARSED_CHARS", 0)

# Its own collection. Client project documents must be distinguishable from
# public web pages at retrieval time: they are labelled differently to a reader,
# they carry a different sensitivity, and they will need a different RBAC filter
# the day FR-28 is built.
COLLECTION = os.environ.get("CLICKUP_COLLECTION", "clickup_internal")

# Where the task documents are written: their own table, apart from the
# corpus, so that nothing from ClickUp can reach the path that hands retrieved
# chunks to a model outside this machine. A key into load_rows.TABLES, not a
# table name, and not configurable: the separation is the point.
DOCUMENT_TABLE = "docs"

ORIGIN = "clickup"
SENSITIVITY = os.environ.get("CLICKUP_SENSITIVITY", "client-confidential")

# Most documents one poll may remove. 0 is no ceiling. When set, it is the
# PRD's "never delete more than 5% in one pass" alarm (FR-25) in its simplest
# form: a mistyped allowlist makes every task in a real list look content-free
# at once, and the ceiling is what stops that emptying the corpus in one poll.
MAX_REMOVALS_PER_POLL = _int("CLICKUP_MAX_REMOVALS_PER_POLL", 0)

# ------------------------------------------------------------------ cleanup

# The poll only ever sees tasks the listing returns, and a deleted task is
# never listed again, so its documents would sit in the index forever. The
# cleanup sweep is the other half; off here turns it off entirely and the
# index keeps whatever it holds.
CLEANUP_ENABLED = os.environ.get("CLICKUP_CLEANUP_ENABLED", "1").strip().lower() in {
    "1", "true", "yes", "on"
}

# A task must come back 404 this many consecutive times, across at least this
# many hours, before anything of its is removed (FR-25). Both conditions, never
# either: three misses inside one afternoon is evidence that one afternoon went
# badly, not that a task was deleted. The corpus sweep uses the same numbers
# against the same failure.
MISSING_RUNS_BEFORE_DELETE = _int("CLICKUP_MISSING_RUNS_BEFORE_DELETE", 3)
MISSING_HOURS_BEFORE_DELETE = _int("CLICKUP_MISSING_HOURS_BEFORE_DELETE", 72)

# If one sweep would remove more than this share of the tasks it knows about,
# it removes nothing and says so loudly. A token that lost its workspace, or a
# ClickUp deploy answering 404 for everything, must not be able to empty the
# index in one pass. 0 disables the ceiling.
MAX_DELETE_FRACTION = _float("CLICKUP_MAX_DELETE_FRACTION", 0.05)

# The sweep runs in the same weekend window the corpus refresh uses, once per
# day of it, and is skipped entirely outside it. Three reasons. It costs one
# request per known task, which is work that should not compete with a
# consultant on a client call. A deleted task stays deleted, so there is
# nothing to gain from noticing sooner. And the 72-hour rule means the earliest
# a removal can happen is the third weekend day it is seen missing, whatever
# the cadence.
#
# The window itself is REFRESH_DAYS, REFRESH_START_HOUR and REFRESH_END_HOUR,
# shared rather than duplicated: two schedules that only happen to agree is how
# they stop agreeing. `--cleanup` runs it by hand at any time.
CLEANUP_ON_SCHEDULE = os.environ.get("CLICKUP_CLEANUP_ON_SCHEDULE", "1").strip().lower() in {
    "1", "true", "yes", "on"
}

# Where the last sweep's date is remembered, so a restart does not start
# another one. An in-memory counter could not survive the reload that happens
# every time a developer saves a file.
CLEANUP_CURSOR_NAME = os.environ.get("CLICKUP_CLEANUP_CURSOR_NAME", "clickup_cleanup")

# How long a reference marked removed is kept before the sweep forgets it. The
# row is the only record that a file was ever on a task, which is why removal
# marks rather than deletes, and it earns that keep twice: a re-upload revives
# it with its original first_seen, and "what did this task carry in August"
# stays answerable. Neither is worth keeping forever, and until this nothing
# ever cleared them.
#
# A quarter, because that is longer than anyone takes to re-upload a file they
# deleted by mistake and long enough that a question about last month still has
# an answer. 0 keeps them forever, which is what every version before this did.
FORGET_REMOVED_AFTER_DAYS = _int("CLICKUP_FORGET_REMOVED_AFTER_DAYS", 90)

CURSOR_NAME = os.environ.get("CLICKUP_CURSOR_NAME", "clickup")

# The gateway is a nightly snapshot, not a live API, and two things follow.
#
# Nothing in it can change between refreshes, so a poll that finds the same
# snapshot it last finished cleanly has nothing to do. The poller then costs
# one `/health` request instead of a full listing (13 pages, minutes) and a
# re-read of every indexed thread (thousands of requests), which is what the
# catch-up sweeps cost on every poll before this. The snapshot is remembered
# in the cursor table under this name, and only after a poll that settled
# everything, so a poll that failed anywhere is simply repeated.
# `CLICKUP_GATEWAY_SKIP_UNCHANGED=0` polls in full every time.
GATEWAY_SNAPSHOT_CURSOR = "clickup_gateway_snapshot"
GATEWAY_SKIP_UNCHANGED = os.environ.get(
    "CLICKUP_GATEWAY_SKIP_UNCHANGED", "1"
).strip().lower() in {"1", "true", "yes", "on"}

# And the snapshot takes minutes to crawl, so a task edited during the crawl
# can arrive in the *next* snapshot with a `date_updated` older than tasks the
# cursor has already passed, and a listing strictly after the cursor would
# never see it. The gateway listing therefore starts this many hours before
# the cursor. A re-listed task that has not changed costs two reads and a
# hash comparison; nothing is written.
GATEWAY_OVERLAP_HOURS = _int("CLICKUP_GATEWAY_OVERLAP_HOURS", 24)

# Where a `--full` run records the tasks it has settled, so a run that dies or
# is stopped resumes instead of re-reading them (clickup.progress). Beside the
# pipeline's other working files by default, which are gitignored; on the VM
# set it under /srv/vault/shared so a deploy swapping releases keeps it.
CHECKPOINT_FILE = os.environ.get("CLICKUP_CHECKPOINT_FILE", "").strip()

POLL_INTERVAL_SECONDS = _int("CLICKUP_POLL_INTERVAL_SECONDS", 900)

REQUEST_TIMEOUT_SECONDS = float(os.environ.get("CLICKUP_REQUEST_TIMEOUT_SECONDS", "30"))
DOWNLOAD_TIMEOUT_SECONDS = float(
    os.environ.get("CLICKUP_DOWNLOAD_TIMEOUT_SECONDS", "120")
)

# ClickUp allows roughly 100 requests a minute per token. The default, 80,
# spaces each client's requests at least 0.75 s apart, so a poll never gets
# refused and a 429 never costs it a minute, and the /attachment client's live
# reads keep headroom. It paces; it never skips work. Each client paces itself,
# so two polls at once can still pass the limit. 0 sends as fast as the API
# answers and lets a 429 do the pacing after the fact.
MAX_REQUESTS_PER_MINUTE = _int("CLICKUP_MAX_REQUESTS_PER_MINUTE", 80)

# Every ClickUp Doc in the workspace, recorded in the reference table each
# poll so `/attachment` can open it live by its link. Never indexed: a Doc is
# read when asked, like a spreadsheet. One listing request per 100 Docs.
DOCS_ENABLED = os.environ.get("CLICKUP_DOCS_ENABLED", "1").strip().lower() in {
    "1", "true", "yes", "on",
}

# Two bounds, because the two halves of a poll cost wildly different amounts.
#
# Looking at a finished task costs one request and one hash comparison. Almost
# every task in a poll window is unchanged, because ClickUp's `date_updated`
# moves when anybody comments, reassigns or logs time, so a task closed on
# Monday keeps reappearing all week. Those are nearly free and there is no
# reason to defer them: a bound here does not save work, it just means the poll
# ends without having looked at tasks that were due.
MAX_TASKS_PER_POLL = _int("CLICKUP_MAX_TASKS_PER_POLL", 0)

# Rebuilding one costs chunking and embedding against the same Ollama that is
# serving live answers, so this stays small. A workspace that closes two hundred
# documented tasks at once is spread over several polls rather than taking the
# model away from whoever is waiting on an answer.
#
# Reaching this bound freezes the cursor, so the deferred tasks are genuinely
# re-read on the next poll rather than skipped past. 0 rebuilds everything that
# changed in one poll, however much that is, against the same Ollama that is
# serving live answers.
MAX_INGESTS_PER_POLL = _int("CLICKUP_MAX_INGESTS_PER_POLL", 0)

# Off unless a deployment turns it on, so importing the API does not silently
# start reaching out to a SaaS.
ENABLED = os.environ.get("CLICKUP_SYNC_ENABLED", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def require_credentials() -> None:
    """Fail loudly, once, rather than 401-ing on every poll.

    Checked per source, because the two paths need different things and the
    combination that cannot work used to pass this check silently: a gateway
    key in CLICKUP_TOKEN with SOURCE left at its old `clickup` default has
    everything this function once asked for, and api.clickup.com refuses it on
    every request. That failed at the HTTP layer, once per task, instead of
    here, once.
    """
    if SOURCE == "gateway":
        # The key, under either name gateway.gateway_key() accepts. No team id:
        # the mirror serves one workspace and takes no team parameter.
        if not (os.environ.get("VAULT_GATEWAY_KEY", "").strip() or TOKEN):
            raise RuntimeError(
                "ClickUp sync is enabled with CLICKUP_SOURCE=gateway but neither "
                "VAULT_GATEWAY_KEY nor CLICKUP_TOKEN is set."
            )
        return

    missing = [
        name
        for name, value in (("CLICKUP_TOKEN", TOKEN), ("CLICKUP_TEAM_ID", TEAM_ID))
        if not value
    ]
    if missing:
        raise RuntimeError(
            f"ClickUp sync is enabled but {', '.join(missing)} is not set."
        )
    # A gateway key cannot reach ClickUp's API, so say so at startup rather
    # than 401-ing on every task for the life of the deployment.
    if TOKEN.startswith("vault_"):
        raise RuntimeError(
            "CLICKUP_TOKEN looks like a gateway key (vault_...) but "
            "CLICKUP_SOURCE is 'clickup', so every request goes to "
            "api.clickup.com and is refused with a 401. Set "
            "CLICKUP_SOURCE=gateway."
        )
