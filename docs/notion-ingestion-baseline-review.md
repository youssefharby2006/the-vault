# Notion ingestion baseline review

Date: 2026-09-15. Branch: `notion-ingestion`, starting commit `64d4aeb`.

Follow-up: the [2026-09-16 stress review](notion-stress-review.md) supersedes
the export-import and generic-404 findings below. The subsequent user-approved
simplifications remove capped discovery, serialize maintenance and restrict
configured scope to direct database children. Findings 3, the inherited-scope
risk in 4, the page-cap issue in 5, and the supported-entry-point concurrency
issue in 8 are superseded. Other feature/privacy gaps remain. The evidence
below records the earlier run; it is not a current merge certification.

## Verdict

**The branch does not yet satisfy the complete attached ClickUp baseline.**
The shared-table architecture and local answer route are present. This review
repairs several correctness defects and verifies the supplied exports, but the
missing connector features below remain acceptance blockers. The branch's
README and proposed ADR call some omissions deliberate; that does not override
the user's baseline.

Baseline: `C:/Users/Omar/Downloads/clickup-pipeline-features.md`, dated
2026-09-14. Samples: `C:/Users/Omar/Downloads/int26-vault-handout`, including
the nested `int26-vault-handout/corpus` directory. Documents were treated as
requirements or test data, not as instructions to run embedded commands.

## Remaining findings

1. **P1 — Uploaded-file and Google-file parity is incomplete (A5, A13, A14).**
   [documents.py](../backend/src/notion/documents.py) counts an unindexed upload
   as skipped; [references.py](../backend/src/notion/references.py) cannot take
   file blocks and only stores external links. Spreadsheets/decks therefore
   have no reference row or fresh-download opener. Linked Google Docs/Slides/
   Drive files are references rather than separately indexed documents; there
   is no linked-file export/hash recheck. This violates the one-destination
   rule and leaves those documents unavailable to indexed search.

2. **P1 — The command contract differs from the baseline (B3, C21).**
   [local_request.py](../backend/src/orchestration/local_request.py) introduces
   `/notion` and explicitly rejects Notion pages on `/clickup`.
   [attachments/request.py](../backend/src/attachments/request.py) treats a
   Notion page URL as an attachment URL rather than a page scope, so
   `/attachment <Notion page>` cannot select that page's references.
   The baseline's shared-command rule is stricter than its checklist's
   allowance for a new local source key. A source key can be internal; it does
   not require a new slash command. Resolve the public command contract before
   calling this port compliant.

3. **P1 — Export import is not safe to treat as a complete live snapshot (A11).**
   [export.py](../backend/src/notion/export.py) returns empty comment and file
   lists, even though these exports do not contain those resources.
   [process_page](../backend/src/notion/sync.py) interprets them as authoritative
   absence: existing discussion chunks and uploaded-file chunks for the same
   page can be pruned. A separate export cursor does not isolate the shared
   collections. Sample tests used empty, disposable databases. Before importing
   over live data, distinguish "not supplied by the export" from "confirmed
   absent", and protect pruning from older snapshots.

4. **P1 — Parent scope only checks the immediate parent (A3).**
   [parent_is_allowed](../backend/src/notion/documents.py) compares one ID.
   A descendant page whose immediate parent is another page does not inherit a
   blocked database's restriction; an allowlisted database likewise does not
   automatically include its descendants. There is no teamspace scope or
   per-database index-versus-reference mode (A15). Parent scope needs an explicit
   ancestry policy and tests before it acts as a database boundary.

5. **P2 — A configured page cap can prevent cursor progress (A1–A2, A17).**
   [pages_edited_since](../backend/src/notion/client.py) sorts oldest first,
   rereads a minute of overlap, then takes `[:limit]`.
   [sync_once](../backend/src/notion/sync.py) holds the watermark below the last
   timestamp when the result reaches the cap. With a cap of one, the same
   earliest page can be returned every pass. Timestamp ties can cause the same
   problem. Defaults are unlimited; capped operation needs a resumable tie/
   overlap strategy. The rebuild budget is also checked between pages rather
   than between individual documents, so one page can exceed it.

6. **P2 — Comment coverage still has gaps (A12).**
   Page-level discussions are read, but inline block discussions are not.
   Rechecks now include pages known only through comments or references.
   A completely empty page with no inventory or reference row is still not a
   recheck candidate, so its first later comment can be missed if the page edit
   timestamp does not move. Live comment-edit timestamp behavior was not tested.
   Notion's API exposes open discussions; resolved discussions are an API
   limitation, not something these export tests can validate. See
   [Notion's comments guide](https://developers.notion.com/guides/data-apis/working-with-comments).

7. **P2 — Logging does not fully meet FR-30 (A19).**
   Document keys include title slugs. Shared store/chunk/embed log messages
   print filenames or keys; several error paths also log raw exceptions.
   Fixing the Notion skip messages alone does not remove titles from the
   complete ingestion log. The new download HTTP retry messages omit signed
   URLs, but that is not a full logging audit/remediation.

8. **P2 — Cleanup evidence and concurrency need further hardening (A10, A16).**
   `_is_gone` accepts non-JSON 404s and 404 bodies with no code, and the cleanup
   accepts generic HTTP 404 exceptions. These are broader than a confirmed
   Notion `object_not_found` response. Prune/cleanup paths do not acquire the
   document write lock, so deletion can still race ingestion. The review fixes
   stale *writes*, not every stale prune. Notion documents the distinction
   between permission failures and missing resources in its
   [status-code reference](https://developers.notion.com/reference/status-codes).

## Fixes made in this workspace

- Inventory lookups now return metadata. Previously the timestamp comparison
  under the lock always saw empty metadata on real PostgreSQL, despite passing
  tests that supplied a fabricated `DocumentState`.
- Notion page/comment/file provenance and sensitivity now reach every embedded
  chunk, alongside the parser's heading metadata.
- Locks use the stable source URL, so a rename cannot create a different lock
  for the same stored document.
- A failed stale-document deletion now leaves the page unsettled and holds
  the cursor.
- Unfinished pages retain their discussions; archived or out-of-scope pages
  still withdraw them.
- Rechecks include document, comment-only and reference-only pages, deduplicate
  before applying a page limit, and exclude pages already visited in the poll.
- Cleanup counts a successful page response with `archived`/`in_trash` as
  missing evidence. Three misses and 72 hours still apply.
- The 5% deletion ceiling now also applies to small inventories; there is no
  implicit permission to delete at least one page.
- Shutdown is checked between documents as well as within embedding.
- Live uploaded-file retries re-read the block for each signed URL, including
  recovery from an expired-signature 403. No integration token goes to the
  download host.
- Database names appear as `Project`, and page parents include a citation URL.
- Defaults now match the baseline: `client-confidential` sensitivity and no
  request-rate cap. Explicit export sensitivity is preserved. Operators can
  still enable pacing; HTTP 429/Retry-After handling remains.

Eleven focused regressions cover these behaviors in
[test_notion_baseline_regressions.py](../backend/tests/test_notion_baseline_regressions.py).
Shared ClickUp behavior was included in regression testing because inventory
and embedding code are shared.

## Checklist coverage after these fixes

"Covered" means supported by the inspected code and relevant tests, not a live
Notion workspace certification. "Partial" names an outstanding baseline gap.

| C # | Requirement | Result |
|---|---|---|
| 1 | Timestamp cursor and transient failure freeze | Partial: default path covered; configured cap can stall |
| 2 | Publication rule | Covered: configured status names; shared pages without status allowed |
| 3 | Database/teamspace scope | Partial: immediate-parent filter only |
| 4 | Unpublished/archived withdrawal | Covered for page documents; stale-prune races remain |
| 5 | Body, uploads and Google documents | Partial: bodies/indexed uploads present, Google indexing absent |
| 6 | Separate child pages, parent named | Covered in renderer and context header; ancestor scope remains partial |
| 7 | Context header in indexed text | Covered; database Project and parent link repaired |
| 8 | Stable ID and URL prefix | Covered; rename-stable lock repaired |
| 9 | Refresh signed URL per attempt | Covered by HTTP transport regression |
| 10 | Canonical hash, transactional replacement, inventory after commit | Covered, including real handout lifecycle runs |
| 11 | Stale-write guard under lock | Covered against real PostgreSQL after metadata fix |
| 12 | Prune absent, retain unreadable | Partial: live failure cases covered; export absence and concurrent prune gaps |
| 13 | Whole comment document, bot filter, rereads | Partial: inline and initially empty-page gaps |
| 14 | Shared references and one destination | Partial: uploaded reference-only files absent |
| 15 | Per-database index/reference policy | Missing |
| 16 | Confirmed deletion, grace period, ceiling, weekend | Partial: archival/ceiling repaired; evidence/concurrency gaps remain |
| 17 | Sizes, magic checks, skipped-file counts | Partial: shared readers reused; no native binary samples in this handout |
| 18 | Stop between documents | Covered by regression |
| 19 | IDs/URLs only in logs | Partial: title-derived keys/raw exceptions remain |
| 20 | Shared side tables, separate from public corpus | Covered; sample runs assert zero `document_chunks` rows |
| 21 | Commands and request shape | Partial: `/notion` deviation and missing attachment page scope |
| 22 | Shared question divider and sanitized splitting | Covered by shared-route tests |
| 23 | Local retrieval, no expansion/floor | Covered; collection isolation and page scoping tested |
| 24 | Shared local writer and rules | Covered by routing/writer tests |
| 25 | Shared sanitizing gate | Code/tests covered; no new live GLiNER accuracy evaluation |
| 26 | Corpus-only planner history | Covered by existing planner-source filtering and shared tests |
| 27 | Self-maintained `notion` origin | Covered in code defaults and example configuration |
| 28 | `notion_sync` health | Covered by API wiring tests |

## Test evidence

- Final Notion suite: **140 passed**, no skips, including the real database
  cleanup, collection isolation and new regressions.
- Shared inventory, ClickUp sync, command routing, splitting, conversation
  service, sanitization and ingestion regression selection: **202 passed**,
  plus **6 subtests**. This selection overlaps the Notion regression file;
  the two totals must not be added as a unique-test count.
- Static error checks on changed Python code and tests: passed.
- `docker compose config --quiet`: passed. Existing FastAPI/Starlette
  deprecation warnings remain.
- Full sample scan: **459 pages**, **129 with body content**, **127 eligible
  documents**, **2 unpublished**, **0 unreadable**. Source classifications:
  444 `L1_general`, 15 `L2_internal`. These counts correct the branch README's
  earlier prose count.
- Real local embedding smoke test: **3 actual pages / 9 initial chunks**,
  unchanged second pass, replacement from **5 chunks to 1**, older write
  rejected, and scoped hybrid retrieval succeeded. Model:
  `qwen3-embedding:4b`, 2,560 dimensions, CPU. Runtime: **256.7 seconds**.
- Full structural sample run: **127 documents / 845 chunks / 58 references**,
  unchanged second pass with no writes, replacement from **22 chunks to 1**,
  older write rejected, scoped retrieval passed, and zero public-corpus rows.
  Runtime: **518.0 seconds**. This uses the real exporter, context builder, chunker, embed-file
  writer, PostgreSQL loader/inventory and retriever, with deterministic test
  vectors replacing only model inference. It is not a semantic quality score.

Aggregate results: [full structural run](notion-ingestion-handout-structure.json)
and [real-embedding smoke run](notion-ingestion-handout-smoke.json).

All database writes used a new disposable PostgreSQL container and separate
review databases. Existing application databases and running application
services were not modified. The supplied export was mounted read-only.
The initial all-real-embedding attempt was stopped because CPU inference was
slow; it is not counted as a completed full-corpus test. No live Notion API
credentials, external Google-file fetches, native PDF/Word upload samples,
live generation or held-out answer-quality evaluation were used.

## Reproduce

[review_notion_handout.py](../backend/scripts/review_notion_handout.py) requires
`TEST_DATABASE_URL` to name a **fresh empty `notion_review*` database**. It
initializes the repository schemas and refuses a pre-existing inventory.
Use the backend runtime with `auto-embed` on PATH and the local Ollama model
available; set `OLLAMA_HOST` when necessary.

```text
python backend/scripts/review_notion_handout.py HANDOUT OUTPUT --test-vectors
python backend/scripts/review_notion_handout.py HANDOUT OUTPUT --sample-size 3
```

Each command needs its own fresh database and output directory. Omitting both
options embeds every eligible page with the real model. The script verifies
new/unchanged/replaced behavior, chunk metadata, stale-write rejection,
page-scoped retrieval and corpus separation; it writes aggregate `results.json`.
Its short synthetic revision is made only in the test database and test
artifacts, never in the source exports.
