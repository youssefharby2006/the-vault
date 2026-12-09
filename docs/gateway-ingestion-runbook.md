# Ingesting the ClickUp gateway corpus: how long, and how to run it

Written 2026-09-22 for whoever runs the first full ingest on the VM. Every
number is measured from the VM against the live gateway that day, or derived
from those measurements with the arithmetic shown. Nothing here was measured
on a developer machine.

**Corrected the same day.** The first version of this runbook said a full
ingest takes 1 to 1.5 hours, on an embedding figure of 0.16 s per chunk. That
figure came from embedding the same text three times in a row, which measured
a warm cache, not the model. The real first ingest, run 2026-09-22, took
**about 17 hours**, 92% of it embedding at 12.4 s per chunk. The numbers
below are from that run.

For keeping the index current after the first ingest, see
[`clickup-gateway-polling.md`](clickup-gateway-polling.md).

## 1. What is in scope by default

The connector reads the whole workspace through the gateway and keeps what
these rules admit (all in `backend/src/clickup/config.py`, each with the
default in code so an empty variable cannot switch it off):

| Rule | Default | Effect |
|---|---|---|
| `CLICKUP_BLOCKED_SPACE_IDS` | `54026097` | Operations (HR, time off, billing) never read |
| `CLICKUP_BLOCKED_LIST_NAMES` | `Admin,Imported from Spreadsheet` | every client's Admin list and the 266-task import skipped |
| `CLICKUP_FINISHED_STATUS_TYPES` | `closed` | finished by type |
| `CLICKUP_FINISHED_STATUSES` | `done` | finished by name (Development, Scitecs Operations) |
| `CLICKUP_REFERENCE_SPACE_IDS` | `60294245` | Templates indexed whatever their status, labelled boilerplate |
| `CLICKUP_RESTRICTED_SPACE_IDS` | `90113843989` | Scitecs Operations labelled restricted |
| `CLICKUP_MIN_EVIDENCE_TIER` | `low` | every thread indexed, labelled by tier |
| `CLICKUP_COMMENTS_ENABLED` | `1` | threads indexed |

What each task yields: its description as one page (with the custom fields,
assignees, dates, hours and checklists in it), and its human comment thread
as one page. The gateway serves no attachments, so no files.

## 2. The corpus, counted

`/api/stats` on 2026-09-22: 6,158 tasks, 13,978 comments, 211 lists.

Tasks the default scope considers, from the per-space, per-status survey:

| Space | Finished (`closed` + named `done`) | Any status admitted | Minus blocked lists | Considered |
|---|---|---|---|---|
| Development | 1,729 + 208 | no | 0 | **1,937** |
| Agencies | 839 + 0 | no | about 350 closed Admin tasks | **about 490** |
| End-Clients | 110 + 0 | no | 5 | **about 105** |
| Scitecs Operations | 178 + 88 | no | 0 | **266** |
| Templates | any | yes (1,309) | 266 (spreadsheet import) | **about 1,040** |
| Operations | blocked | | | 0 |
| **Total** | | | | **about 3,840 tasks** (estimate) |

The real run listed **4,662** tasks: more than the estimate, because the
listing also admits tasks the index already held that have since left a
finished status, so their pages can be removed, and because the mirror had
grown since the survey.

Not every considered task yields a page. A task with an empty description
and no human comment yields nothing, and Templates descriptions average 62
characters (most are blank task names in a template list). Expect roughly:

- **Description pages: about 2,300**, about 1.6 million characters
  (Development 545k, Agencies 727k less Admin, Scitecs 418k, End-Clients
  268k, Templates 81k, then the finished-only cut).
- **Thread pages: about 2,100**, about 3.0 million characters. Measured by
  reading every task's thread once (6,158 requests, 50 minutes): 12,227
  human comments after the gateway hides the bots, 1,370 of them replies.
  Development alone is 9,238 comments on 1,457 tasks (1.75M characters);
  Agencies 1,588 on 287 tasks (680k); End-Clients 593 on 119 (324k);
  Scitecs Operations 731 on 224 (274k); Templates 32; Operations 45,
  blocked. Length bands match the guide: 10% over 500 characters, 31%
  between 150 and 500, 46% between 40 and 150, 12% under 40.

That estimate was about 6,000 chunks. The real run wrote about **4,400**
(1,900 description pages and 1,650 threads by 97%), because many tasks
yield a page shorter than one chunk.

## 3. Where the time goes

Measured over the real first ingest, 2026-09-22, from its own log (3,536
documents, 4,312 chunks, 16 hours to 97%):

| Cost | Measured | Per full ingest |
|---|---|---|
| Embedding | **12.4 s per chunk** on average (median 8 s, 90th percentile 22 s), `qwen3-embedding:4b` on the VM's CPU, using about 4 of its 8 cores | about 4,400 chunks, **about 15 hours**, 92% of the run |
| Reading each task in full plus its thread | 0.15-0.3 s per request, two per task | 4,662 tasks, **about 40 minutes** |
| Listing every task | 500-task page: 16-17 s, 5-7 MB | 13 pages, **2-6 minutes** |
| The closing re-check sweeps | 2 requests per indexed thread, at about 137 threads a minute when nothing changed | **15-25 minutes** |
| Chunking, hashing, writing | negligible against the above | |

**A first full ingest is about 17 hours, and embedding is almost all of it.**
Start it in the evening. While it runs, the embedder is busy, and every
question a consultant asks also needs an embedding, so answers are slower
until it finishes. A rule of thumb for any future corpus: hours = chunks
÷ 290.

The obvious lever, if this ever matters: a smaller embedding model is
faster, but it is a different vector space, so the whole corpus would need
re-embedding with it, and the corpus side (HubSpot docs) as well. That is a
decision, not a setting.

**A routine poll** after that costs one request when the gateway has not
refreshed, and after its nightly refresh the listing, two requests per
changed task, the re-check sweeps, and about 12 s per changed chunk. See
[`clickup-gateway-polling.md`](clickup-gateway-polling.md).

Nothing is re-embedded that did not change: every page is hashed and the
inventory row holds the last hash, so an unchanged task costs one lookup.

## 4. Before the first run

On the VM, as `vault`:

```bash
# 1. The gateway answers with the key in .env.server (never prints it)
python3 /srv/vault/repo/ops/check_forge_gateway.py --env-file /srv/vault/.env.server

# 2. The deployed code is the merged branch
git -C /srv/vault/repo log --oneline -1

# 3. The embedder is loaded (first call takes ~49 s, later ones ~0.2 s)
curl -s localhost:11434/api/tags | grep -o 'qwen3-embedding[^"]*'
```

Check `/srv/vault/.env.server` once: `CLICKUP_SOURCE=gateway`,
`VAULT_GATEWAY_KEY` set, and `CLICKUP_SYNC_ENABLED` appears **twice** in the
file today (`=1` then `=0`; systemd takes the last). Remove the first line
so the value is what it looks like.

## 5. Running it

Use `ops/clickup_ingest.sh`, as `vault`, from the deployed release. It
loads `/srv/vault/.env.server` itself and runs the ingest in a tmux session,
so a dropped SSH connection does not end it.

Do not load the env file with `set -a; . /srv/vault/.env.server`: a value
with a space in it (`CLICKUP_BLOCKED_LIST_NAMES=Admin,Imported from
Spreadsheet`) makes the shell run the rest of the line as a command. The
script reads the file line by line, the way systemd does.

**Everything:**

```bash
/srv/vault/current/ops/clickup_ingest.sh start
```

A live progress bar:

```
[##############............] 1,240/3,840  32%  new 812  changed 3  same 425  threads 540  chunks 2,960  err 0  11.8 tasks/min  ETA 3h40m
```

`Ctrl-b d` leaves it running; `clickup_ingest.sh attach` brings the bar
back. Detail (one line per gateway request) goes to a log beside the
checkpoint, not the terminal; warnings and errors still show above the bar.

**If it stops, for any reason, run `start` again.** It resumes. Every task
the ingest settles is recorded, with the version it settled at, in
`/srv/vault/shared/clickup-full-ingest.json` (outside the release, so a deploy
keeps it), written after every task. A restarted run skips those without
reading them from the gateway, re-reads anything that failed or changed
since, and the counts carry on from where they were. Verified on the VM on
2026-09-22: a second run of the same command reported "Resuming: 13 of 20
task(s) already done" and read only the remaining ones. The one task in
flight when it died is redone; its database write is atomic, so it is never
half-written.

| Command | Does |
|---|---|
| `clickup_ingest.sh start` | start, or resume, and watch |
| `clickup_ingest.sh start --max-ingests 50` | a small batch: stops after 50 pages are written |
| `clickup_ingest.sh attach` | watch a running ingest again |
| `clickup_ingest.sh status` | the bar from the checkpoint, from any shell |
| `clickup_ingest.sh stop` | stop after the current document (or `Ctrl-C` once in the session; twice forces it) |
| `clickup_ingest.sh log` | follow the detailed log |
| `clickup_ingest.sh restart` | discard the checkpoint and start over |

Once a full ingest finishes, the checkpoint is marked finished and the next
`start` begins a new pass rather than resuming. That new pass hash-compares
everything, so nothing unchanged is written again.

Without the script, the same thing by hand from `/srv/vault/current/backend`:
`python -m src.clickup --full` (progress and resume), `--status`,
`--restart`, `--no-progress` for plain logs.

**Scope a backfill by count, never by allowlist.** A `--full` run with
`CLICKUP_ALLOWED_LIST_IDS` set treats every task outside the list as out of
scope and prunes it. That emptied 54 of 58 documents on 2026-09-16.

**The poller, for routine updates:**

```dotenv
CLICKUP_SYNC_ENABLED=1
CLICKUP_POLL_INTERVAL_SECONDS=3600
```

in `/srv/vault/.env.server`, then `sudo systemctl restart vault-api.service`.
It polls from the cursor, and once a day in the weekend window runs the
cleanup sweep that removes tasks the gateway no longer has (three misses
across 72 hours, 5% ceiling).

## 6. Reading the result

The poll prints one summary line, for example:

```
clickup sync: seen 40, eligible 31, inserted 10, replaced 0, unchanged 0, ...
```

and every error under it. The tables to check:

```sql
select collection, count(*) from internal_document_chunks group by 1;
select collection, count(*) from task_comments group by 1;
select sensitivity, count(*) from ingested_documents where origin='clickup' group by 1;
select metadata->>'clickup_evidence_tier', count(*)
  from ingested_documents where origin='clickup' and collection='clickup_comments' group by 1;
```

The live bounded run from the branch, 2026-09-22, is recorded in section 7.

## 7. The bounded live run, 2026-09-22

From a worktree of the branch at `bb6f508` under `/tmp` on the VM, with the
service's venv, `.env.server` and database:

```
python -m src.clickup --full --max-tasks 40 --max-ingests 10
```

Summary line:

```
10/40 task(s) in scope: 10 new, 0 replaced, 0 unchanged, 0 skipped, 0 failed,
0 removed (21 chunk(s)); comments: 9 written, 9 unchanged, 0 removed,
9 rechecked; references: 7 added, 0 removed, 30 deferred to the next poll
poll wall time: 371 s
```

| Table | Before | After |
|---|---|---|
| `internal_document_chunks` (`clickup_internal`) | 200 | 210 |
| `task_comments` (`clickup_comments`) | 13 | 24 |
| `ingested_documents`, ClickUp documents | 110 | 120 |
| `ingested_documents`, ClickUp threads | 13 | 22 |
| threads with an evidence tier | 0 | 9 (6 high, 3 medium) |
| cursor | 1789400259168 | unchanged, as `--full` promises |

The ten new pages carry `clickup_date_created`, `clickup_date_closed`,
`clickup_priority`, `clickup_sensitivity` and, on threads, the six evidence
keys. None carries `clickup_assignees`: the forty oldest tasks are from 2021
and have nobody assigned any more, which is the data, not the code (the unit
tests cover the field end to end).

One thing the run surfaced: the 30 "deferred" references are tasks indexed
by the 2026-09-14 poll that the mirror answers 404 for (`86cb02awz` and
friends). The mirror holds 5,704 of ClickUp's tasks, not all of them. They
are logged at INFO, never treated as deletions on sight, and leave the index
through the cleanup sweep after three misses across 72 hours (FR-25).
