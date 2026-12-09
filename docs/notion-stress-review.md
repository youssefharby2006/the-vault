# Notion stress review

Date: 2026-09-16. Branch: `notion-ingestion`, based on `64d4aeb` plus the
existing uncommitted baseline fixes.

The subsequent [final integration review](notion-final-integration-review.md)
records the merged application regression run and real Notion lifecycle test.

## Decision

**The three reproduced blockers are addressed by user-approved simplifications.**
The narrower contracts and their tradeoffs are below. This clears those three
findings, not the entire earlier baseline: in particular, title-derived keys
and raw exceptions can still expose confidential data in logs. These remaining
limitations must stay visible in the PR; this review does not certify
production safety.

## Changes made

- Simplified export import to **seed missing page bodies only**. Exports
  cannot replace existing bodies or reconcile/prune comments, uploaded files,
  or references. An export extraction timestamp cannot establish that its
  contents are newer than live data. The insert-only check runs again under
  the live writer's document lock, protecting against an intervening insert.
- Required a structured Notion `404 / object_not_found` response before
  treating a failed fetch as missing-resource evidence. Generic, malformed,
  proxy-generated and differently coded 404 responses leave deletion counters
  alone. Successful responses declaring archival retain the prior behavior.
- Rejected malformed paginated resource listings instead of interpreting
  them as an authoritative empty/partial block or comment tree. Listings
  require an array of objects and a boolean `has_more`; missing/repeated
  continuation cursors remain errors.
- Serialized ordinary document/comment pruning with the corresponding write
  lock and re-read the inventory version before deletion. A newer stored
  version is preserved; lock contention leaves the page unsettled and holds
  the cursor. Whole-run serialization below additionally prevents concurrent
  source snapshots and cleanup from interleaving through supported entry points.
- Added adversarial and concurrency tests, and updated connector docs and the
  proposed ADR to state the narrower export behavior.

The response validation follows Notion's documented
[error codes](https://developers.notion.com/reference/status-codes) and
[pagination fields](https://developers.notion.com/reference/intro#pagination).
No new dependency or database migration was introduced. Existing workspace
changes and historical handout results were preserved.

## Simplifications, in implementation order

1. **Removed capped discovery.** Removed `--max-pages`, `max_pages`,
   `NOTION_MAX_PAGES_PER_POLL`, source-list slicing and the truncated-cursor
   special case. Every page in the discovered window is considered, including
   all timestamp ties. Expensive rebuilding still has the existing budget,
   checked between pages; request pacing remains available.
2. **Removed concurrent maintenance.** `sync_once` (live and export) and
   `cleanup.sweep` acquire the same `notion-maintenance` filesystem lock before
   source/inventory reads and keep it throughout the run. This reuses the
   existing heartbeat and cross-process lock implementation. A competing job
   defers immediately. Deferred, stopped or failed scheduled cleanup remains
   due. Low-level helpers are internal to these locked operations.
3. **Removed nested-page support when scope filters are enabled.** One shared
   `page_in_scope` predicate admits only direct database children when either
   allow/block list is nonempty. Blocked IDs win; missing/unknown parent types,
   standalone pages and nested pages are excluded. Both lists empty retains
   unfiltered shared-page behavior. Excluded live pages withdraw their stored
   body, files, comments and references, even when new comment/reference
   ingestion is disabled. Export imports remain non-destructive.

The three former expected failures were replaced with passing tests of these
contracts in [test_notion_stress.py](../backend/tests/test_notion_stress.py).
The cleanup regression now exercises the public locked entry points against
real PostgreSQL, with a barrier after missing evidence is recorded: the
intervening ingest must defer, then succeed after cleanup releases the lock.

## Operator implications

- Remove the old page-cap setting and CLI flag. Discovery is always complete.
- Every maintenance worker must share `backend/src/ingestion_pipeline/locks`.
  The development Compose bind mount shares it with the host. Run container
  maintenance with `docker compose exec backend` rather than a separate checkout.
  This is a single-machine/shared-filesystem contract, not distributed locking.
- Scope lists now take database IDs. After changing them, run a live
  `python -m src.notion --full`, inspect removal/error counts and retry any
  incomplete run. Normal rechecks also withdraw known pages outside the edit
  window. Unreadable pages remain subject to confirmed-missing cleanup.
- No application index was modified as part of this review. Existing content
  withdrawal was tested only in the disposable database.

Other baseline gaps remain documented in the
[earlier review](notion-ingestion-baseline-review.md): linked Google document
indexing, reference-only uploaded files, command parity, inline/initially empty
page discussions, per-database policy and logging. These additional requirements
were not removed by the approved simplifications.

## Validation

- After merging main at `6cb9e07` and resolving retrieval/metadata overlap:
  **2,235 passed, 309 subtests passed, 10 skipped, no expected failures** in
  306.07 seconds. This is the full merged backend suite against a fresh,
  disposable PostgreSQL database; the skips are the same missing ClickUp
  samples. Python error checks and compilation, frontend lint/types/build,
  Compose validation and deployment shell syntax passed. The local Linux
  image lacked `systemd-analyze`, so unit validation remains with CI; no
  systemd unit was changed by this PR. The new
  [server guide](notion-server-deployment.md) documents the host deployment.

- Full backend suite after simplification: **2,114 passed, 309 subtests passed,
  10 skipped, no expected failures** in 287.62 seconds. All skips are ClickUp
  comment sample tests whose local `samples.jsonl` fixture is absent. This
  suite overlaps the focused run below; do not add their totals.
- Final focused Notion suite after simplification: **185 passed, no skips,
  no expected failures**. Includes real PostgreSQL inventory, cleanup,
  withdrawal of all four content types, and retrieval isolation checks.
- Cross-process maintenance exclusion and release are tested with a separate
  Python interpreter. Live sync and export both defer before inventory reads;
  cleanup defers before any reads or housekeeping writes.
- Concurrent writer stress: **64 differently named revisions, 16 threads**,
  using the actual filesystem document lock. Successful writes advance
  monotonically, revision 64 wins, and no lock files remain.
- Pagination stress: **10,000 blocks across 100 responses**, with exact order
  and completeness verified. Malformed responses and repeated cursors are
  tested separately through HTTP mock transports.
- Export tests cover nonempty, empty and draft snapshots over existing live
  documents, inserting missing bodies, and an intervening live writer.
- Backend Ruff error checks, Python compilation, both development and server
  Compose configuration validation, and staged/unstaged diff checks: passed.
- Frontend lint, type checking and production build: passed. Existing React
  fast-refresh warnings and unresolved local font URLs were reported.

The database tests used a separate disposable PostgreSQL container bound to
loopback port 55439, with both `TEST_DATABASE_URL` and `DATABASE_URL` pointed
at that container. No application database was used by these tests. Fresh
`.test-tmp` directories avoided an existing Windows pytest temp permission
problem. An initial attempt had nine fixture setup errors for that reason;
the subsequent focused run had none.

No live Notion API, production load/soak, fresh model embedding, held-out
retrieval quality or answer-quality certification was performed. HTTP stress
uses mock transports; the local database and filesystem locking are real.

To reproduce, initialize a disposable database with `chunks.sql` followed by
the repository migrations; set both database variables to it, then run from
`backend/` with the existing Python environment:

```text
python -m pytest tests/test_notion_stress.py -q -p no:cacheprovider
python -m pytest tests/test_notion_stress.py -k "discovery or scope or maintenance or cleanup" -q
```

On this Windows workspace, add `--basetemp=../.test-tmp/NEW-UNIQUE-DIRECTORY`.
Both commands are expected to pass; there are no remaining `xfail` markers
in the Notion stress tests.
