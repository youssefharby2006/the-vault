# The ClickUp gateway connector: implementation, start to finish

Branch `gateway-connector`, cut from `main` at `8a12f92` on 2026-09-22.
Written for the three developers and whoever reviews the PR.

The connector feeds the existing vector database with the Meticulosity
ClickUp workspace, read through the Forge gateway, on a poll that re-ingests
nothing it already holds. It reuses the ClickUp ingestion pipeline that was
already built (`backend/src/clickup/`) and adds what the two intern guides
(`vault_gateway_setup_for_interns.md`, `vault_clickup_ingestion_guide.md`)
ask for and the pipeline did not yet do. This document is the whole path:
what was verified first, what was measured, what was decided, what was
built, how it was tested, and what is deliberately not done.

## 1. Precondition: the gateway is reachable from the VM

Checked before anything was written, from the VM itself
(`vault@100.81.101.92`, hostname `intern-rag`), using the key already in
`/srv/vault/.env.server`:

```
$ python3 /srv/vault/repo/ops/check_forge_gateway.py --env-file /srv/vault/.env.server
Forge DNS: 100.127.209.119
GET /api/me: HTTP 200
GET /health: HTTP 200
PASS: Forge answered authenticated read-only requests; ingestion was not started.
```

`VAULT_GATEWAY_KEY` is set in that file (the check reads it from there and
never prints it). `CLICKUP_SOURCE=gateway` and `VAULT_GATEWAY_URL` are set.
`CLICKUP_SYNC_ENABLED` appears twice in the file, `=1` then `=0`; systemd
takes the last value, so the poller is off until an operator turns it on.
`vault-api.service` was active and `/srv/vault/repo` was on `main` at
`8a12f92`.

## 2. What the pipeline already did on `main`

Everything below was in place and is reused unchanged:

| Piece | File | What it does |
|---|---|---|
| Gateway client | `clickup/gateway.py` | Bearer `vault_...` key, `/api/spaces`, `/api/folders`, `/api/lists`, `/api/tasks` paged at 500, `/api/tasks/{id}` for the `raw` ClickUp object, `/api/tasks/{id}/comments` with replies attached; no throttle; attachments and Docs report themselves absent |
| Source switch | `clickup/config.py`, `sync.sync_once` | `CLICKUP_SOURCE=gateway` (the default); a gateway key pointed at ClickUp's API is refused at startup |
| Change detection | `sync.ingest_document`, `ingest_comments` | SHA-256 of the built page against the inventory row; unchanged costs one lookup; a stale read never replaces a newer write (`date_updated` under the document lock) |
| Cursor | `sync_cursors.clickup` | Watermark on `date_updated`, frozen on the first unsettled task; advisory on the gateway because it has no "changed since" filter, so a poll lists the whole corpus and filters |
| Documents | `clickup/documents.py` | Description page with a provenance header, custom fields rendered by `fields.py` (never `Access & Credentials`, never formulas), Templates labelled `boilerplate` |
| Threads | `clickup/comments.py` | One document per task thread, bots dropped, replies marked, own hash |
| Scope | `config.py` | Operations blocked in code (`54026097`), list allow and block lists |
| Freshness | `clickup/cleanup.py` | Three consecutive misses across 72 hours before removal, 5% ceiling per sweep, a 5xx or timeout never counts |
| Poller | `sync.run_forever` | `CLICKUP_SYNC_ENABLED=1` starts it inside the API on `CLICKUP_POLL_INTERVAL_SECONDS` |
| Manual runs | `python -m src.clickup [--full] [--max-ingests N]` | One pass by hand |

## 3. What was measured on 2026-09-22

Read-only survey from the VM against the live gateway (aggregates only; the
script printed no task text, no names and no key).

**Corpus.** `/api/stats`: 6 spaces, 65 folders, 211 lists, 6,158 tasks,
13,978 comments, 2,795 custom field definitions. Last mirror refresh took
307 s over 418 ClickUp calls.

**Tasks by space and status type.**

| Space | Tasks | closed | done-type | open/custom | Description chars |
|---|---|---|---|---|---|
| Development | 2,076 | 1,729 | 208 | 139 | 545k |
| Agencies | 1,474 | 839 | 146 | 489 | 727k |
| Templates | 1,309 | 37 | 0 | 1,272 | 81k |
| Scitecs Operations (private) | 710 | 178 | 88 | 444 | 418k |
| Operations (blocked) | 340 | 190 | 11 | 139 | 133k |
| End-Clients | 249 | 110 | 60 | 79 | 268k |

**What `done` means differs by space.** In Development and Scitecs
Operations the terminal status is literally named `done` (208 and 88 tasks).
In Agencies and End-Clients the `done` *type* is `approved` (56), `quoted`
(10), `rejected` (17), `cancelled` (32), `client qa` (71) and `qa` (20): none
finished. So the finished rule matches the status *name* `done` and keeps
the type rule at `closed`.

**Templates never close.** 1,196 of 1,309 are `open`. Reference material
has to be admitted by space, not by status.

**Admin lists repeat per client.** 40 lists named `Admin` with the same
21/38/63 task shapes across folders; the guide says skip them.
`Imported from Spreadsheet` holds 266 tasks.

**The task object.** The flat listing carries `assignees`, `priority`,
`tags`, `time_estimate`, `time_spent`, `date_created`, `date_closed`,
`due_date`, `watchers` and `custom_fields`. The full `raw` object adds
`checklists`, `creator`, `dependencies`, `linked_tasks` and no
`attachments` key at all.

**Gateway speed.** `/health` 1.1 s, `/api/spaces` 0.7 s, a 500-task page
16-17 s and 4.7-6.7 MB (every row carries its description). A full listing
of 6,158 tasks is 13 pages, about 2-6 minutes depending on load. The guide's
"as fast as you like" holds for concurrency, not for latency.

**Embedding on the VM.** `qwen3-embedding:4b` through Ollama: 49 s for the
first call (model load). A repeat of the same input then took 0.15-0.17 s,
which was a cache, not the model: over the real first ingest the cost was
**12.4 s per chunk** (median 8 s, 90th percentile 22 s, 4,312 chunks), and
it was 92% of the 17-hour run. The existing ClickUp chunks average 765
characters.

**Already indexed on the VM.** 110 documents (200 chunks) and 13 threads
from a 2026-09-14 poll, cursor at `1789400259168`.

## 4. Decisions

Asked and answered on 2026-09-22, in order of how much they shape the build.

1. **Evidence classification is rule-based and labels every tier.** The VM
   cannot run a model to judge a thread, so section 6 of the guide is done by
   rule (`quality.py`). Every thread is indexed and carries its tier in the
   header and metadata; the ClickUp writer's rules say a low-tier claim is
   presented as unverified. `CLICKUP_MIN_EVIDENCE_TIER=medium` drops the low
   tier instead. Chosen over dropping because the rule is crude and a terse
   real record should be labelled, not lost.
2. **Templates are indexed whatever their status**, labelled `boilerplate`
   (`CLICKUP_REFERENCE_SPACE_IDS`, default Templates). The content floor
   still skips the empty ones.
3. **`done` counts as finished by name** (`CLICKUP_FINISHED_STATUSES=done`),
   per the measurement above.
4. **Admin lists and the spreadsheet import are blocked by name**
   (`CLICKUP_BLOCKED_LIST_NAMES`), because an id list cannot follow a new
   client's Admin list.
5. **Scitecs Operations is labelled `restricted`**
   (`CLICKUP_RESTRICTED_SPACE_IDS`), not blocked: the guide puts it in the
   ingest column with a handle-with-care note, and the label is what a
   future permission filter reads (FR-28).
6. **The integration test is one bounded live poll on the VM.** Accepted
   with the note that it writes to the production database and prunes any
   already-indexed Admin-list documents it reaches; nothing is lost at
   source.
7. **Credentials are not filtered at parse time**, unchanged: the
   2026-09-16 ruling is that ClickUp text is stored raw and sanitized at
   generation, and the gateway already strips `Access & Credentials`. The
   guide's "write the filter before the crawler" is a known, recorded
   deviation.

## 5. What was built

Every change is behind an environment variable with a default the code
carries, so an empty value in compose cannot switch a rule off.

### `clickup/model.py`

`Task` gains `assignees`, `priority`, `tags`, `date_created`, `date_closed`,
`due_date`, `time_estimate_ms`, `time_spent_ms` and `checklists`
(`Checklist` and `ChecklistItem` dataclasses), all defaulted so every
existing constructor still works. Assignees are usernames only, never
emails. `Task.is_indexable` is finished-or-in-a-reference-space, and is
what the listing filters and the comment path now check; `is_finished` is
unchanged.

### `clickup/native.py` (new)

Renders the native fields: `Assignees`, `Priority`, `Tags`, `Created`,
`Due`, `Closed`, `Estimated: 3 h`, `Logged: 0.5 h` as header lines;
checklists as a `## Checklist:` section with `[x]`/`[ ]` items; typed
metadata (`clickup_assignees` list, `clickup_time_spent_hours` float, ISO
dates). Zeroes and watchers are never rendered.

### `clickup/quality.py` (new)

`assess(task, comments) -> Evidence`. Four axes scored 0-3 by word lists and
regexes: specificity (HubSpot object nouns, quoted names, counts),
verifiability (portal links strongest, then filenames and screenshot
mentions, then other links), completeness (overlap with the description's
content words, any single comment over 500 characters), outcome (result
verbs against activity phrases, open items named counting in favour). Tier:
`high` needs a score of 8 with named objects and an outcome; `medium` needs 4
with either named objects or an artifact; else `low`. `Evidence.header_lines()`
is what the page says; `Evidence.metadata()` is what the chunk rows carry.

### `clickup/config.py`

`FINISHED_STATUS_NAMES` default `done`; `BLOCKED_LIST_NAMES`
(`Admin,Imported from Spreadsheet`); `REFERENCE_SPACE_IDS` (Templates);
`RESTRICTED_SPACE_IDS` (Scitecs); `RESTRICTED_SENSITIVITY`;
`MIN_EVIDENCE_TIER` validated at import. A `_names()` helper with the same
set-and-empty fallback as `_ids()`.

### `clickup/documents.py`

`list_is_allowed(list_id, list_name="")` applies the name block;
`task_is_in_scope` and `task_is_eligible` pass the name; `references.py`
does too. `task_is_eligible` uses `is_indexable`. `sensitivity_for()`
returns `boilerplate`, `restricted` or the default. The header gains the
native lines; `_task_scope` gains the native metadata. The description page
now reads header, then `BRIEF_NOTE` ("this is the request as written; what
was delivered is in the task's discussion"), then the description, then the
checklist section.

### `clickup/comments.py`

The thread is scored after the bot filter and before the document is built;
below the floor it returns `None`, which the sync path already treats as
"prune whatever was there". The header carries the native lines and the
evidence lines; the metadata carries `clickup_sensitivity` (it had none),
the native keys and the six evidence keys.

### `clickup/sync.py`

`_sensitivity_of(document)` stamps the page front matter and the inventory
row with the document's own label instead of the deployment default, so the
three now agree. The comment path checks `is_indexable`.

### `clickup/gateway.py`, `clickup/client.py`

The listing filter uses `is_indexable`. The gateway's flat listing task
carries assignees, priority, closed date and times. `get_task` reconciles
names with `dataclasses.replace` rather than a hand-built `Task`, which is
the bug class that had dropped custom fields once.

### `orchestration/nodes/local_answer.py`

`LOCAL_RULES` gains one rule: a source headed `Evidence: low` is presented as
an unverified claim; `Evidence: medium` is partly verified; a source headed
with the brief note describes what was asked, not what was delivered. This
is the only change outside the connector.

### Configuration surface

`docker-compose.yml` passes the five new variables through with the code's
defaults; `.env.example` documents each with the measurement behind it;
`.env.server.example` lists them beside the gateway settings and suggests an
hourly poll, since the mirror refreshes nightly and a full listing costs
minutes.

## 6. Tests

New, all offline (fakes and `httpx.MockTransport`):

- `tests/test_clickup_native.py`: parsing of every native field, usernames
  never emails, zeroes and watchers not rendered, checklist ticks, typed
  metadata.
- `tests/test_clickup_quality.py`: the guide's strong example scores `high`,
  its weak example `low`, pings never rise on volume, a portal link is the
  strongest artifact, the floor drops tiers below it, bots are excluded from
  the score, the header and metadata carry the tier.
- `tests/test_clickup_gateway_scope.py`: Admin blocked by name in every
  folder, whole-name case-insensitive match, `done` by name and not by type,
  an open template indexable and boilerplate, Scitecs restricted on both
  document kinds, page and inventory take the document's label, the brief
  note sits between header and body, the gateway listing admits an open
  template and carries who did it, name reconciliation keeps native fields.

Existing ClickUp, attachment and reference suites run against the change;
results are in the PR.

## 7. Integration

One bounded live poll on the VM from a checkout of this branch under
`/tmp`, with the VM's own venv, `.env.server` and database, capped by
`--max-ingests`. The command, its summary line and the rows it wrote are in
the PR description and in `docs/gateway-ingestion-runbook.md`.

## 8. Added after the first ingest

**The full ingest shows progress and resumes** (`clickup/progress.py`,
`ops/clickup_ingest.sh`). A JSON checkpoint records each task the run
settles and the version it settled at, saved after every task, so a run that
stops for any reason continues where it left off. The script runs it in tmux
on the VM. The API's own poller passes no observer and is unaffected.

**The poller is built for a nightly snapshot** (`sync.py`, `gateway.py`).
Before this, every hourly poll re-listed the gateway and re-read every indexed
thread and reference: thousands of requests an hour, for data that changes
once a night. Now a poll first reads the gateway's `last_sync_at`. If a
complete, error-free poll already read that snapshot, the poll stops after
that one request. After a refresh, the listing starts 24 hours behind the
cursor, so a task edited while the mirror was crawling, which arrives a
night late with an older timestamp, is still picked up. Both are
gateway-only: a source without a snapshot marker (ClickUp's live API) polls
exactly as before. Documented for operators in
[`clickup-gateway-polling.md`](clickup-gateway-polling.md).

**An independent review of the branch found six bugs, all fixed with a test
each:**

| Bug | Effect | Fix |
|---|---|---|
| A resumed `--full` that failed before listing (gateway down) marked its checkpoint finished | The next `start` threw the saved progress away and began again | Finished requires that the listing happened |
| A `--max-tasks` run that settled all its tasks said "complete" | The rest of the source was never offered | A truncated listing counts as stopped |
| With a task cap, the overlap could fill every poll | The cursor could stop moving | The cap applies only past the cursor |
| Two minutes logged rendered as `Logged: 0 h` | A meaningless header line | The rounded hours decide |
| `clickup_ingest.sh restart` attached to an open session | The restart silently did not happen | It refuses and says why |
| The script's env loader kept quotes, `\r` and trailing spaces | A value could differ from what systemd reads | Parsed the way systemd does |

A seventh finding applies to ClickUp's own API only: a ClickUp Doc parented to
an `Admin` list is still recorded as a reference, because the Docs listing
carries no list name. The gateway serves no Docs, so it cannot happen on the
deployed source. It is recorded here rather than fixed.

## 9. Not done, and why

- **Attachments.** The gateway serves none. Filenames named in comments
  count as artifacts in the evidence score; nothing can be opened.
- **Following artifacts on medium-tier threads.** Portal links need a
  sign-in and are recorded as references, never opened (unchanged). Public
  Google files were already fetched.
- **A held-out check of the evidence rule.** No labelled set exists. The
  rule is documented, stingy with `high`, and every tier is kept, so it can
  be wrong without losing a document.
- **Watchers, dependencies, linked tasks, creator, `time_entries`.** Not
  rendered; the first is noise, the rest wait for a question that needs
  them.
- **RBAC on `restricted`.** The label exists; nothing reads it (FR-28).
- **Rewriting the guide's parse-time credential rule.** A recorded
  deviation, owed to whoever owns the guide.
