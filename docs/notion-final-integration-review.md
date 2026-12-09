# Final integration review: Notion into main

Date: 2026-09-16. PR: [#34](https://github.com/OmarElgaafary/The-Vault/pull/34).
Source branch: `notion-ingestion`. Target: `main`.

## Tested revision and scope

Main at `6cb9e07cd782310bfb0ce3c5e27a196ecded239f` is already an ancestor of
the Notion application revision `411a23f39f164aa75ac63b02a6e9432ed3bf9e12`.
There is no additional application-code merge to simulate for that base.
The final review adds a repeatable integration test and synthetic manual
fixture; it changes no application behavior, dependencies or schemas.

## Real Notion lifecycle integration

[test_notion_pipeline_integration.py](../backend/tests/test_notion_pipeline_integration.py)
uses the real Markdown storage, auto-embed chunker, Qwen3 4B embedding model,
PostgreSQL tables and hybrid retrieval through the application search tool.
Only the Notion source is simulated: it supplies fictional page, TXT upload,
discussion and external-reference data. No live Notion workspace is modified.

The test verifies these transitions against stored rows and retrieved text:

1. A Done page and TXT upload produce embedded, retrievable documents;
   discussion chunks and an external reference are stored separately.
2. An unchanged full scan causes no additional embedding calls, chunk writes
   or changes to the inventory's `last_indexed` timestamp.
3. A failed source read preserves existing chunks and does not advance the
   cursor. A later successful read replaces Friday with Monday, and neither
   stored chunks nor retrieval retain Friday. The unchanged upload is retained.
4. Changing Done to Not started removes body/upload chunks and inventory rows;
   page-scoped retrieval returns no documents. Discussions and references
   intentionally remain available while a page is unfinished.
5. Restoring Done reindexes the documents and makes Monday retrievable again.
6. Removing the database from scope withdraws bodies, uploads, discussions
   and references, including when new comment/reference ingestion is disabled.

The focused real-service test passed in 55.43 seconds. An initial test assertion
incorrectly expected the unchanged upload to be rebuilt with the edited body;
the assertion was corrected to verify that it stays unchanged. No application
fix was needed.

## Application regression coverage

The full final backend run passed: **2,236 tests and 309 subtests passed,
10 skipped, no failures or expected failures**, in 338.64 seconds. All ten
skips require the absent local ClickUp `samples.jsonl` fixture. The new real
Notion integration test ran successfully in this suite as well as separately.
No new application integration blocker was found in these checks.

| Area | Evidence |
|---|---|
| API startup and shutdown | Separate smoke run executes the actual application lifespan against the disposable database; health is `ok`, the graph is ready, and startup has no error. |
| Database/retriever wiring | Corpus, ClickUp, Notion and comments retrievers all load during the startup smoke. Shared source isolation is also exercised by the regression suite. |
| Browser UI and authentication | Compiled frontend serves HTML; anonymous ask/upload requests return 401. Frontend lint, TypeScript and production build pass. |
| Accounts and conversations | Full suite covers authentication, session and CSRF behavior, account operations and conversation ownership/persistence. |
| Answering and routing | Full suite covers normal questions, mixed requests, local source commands, attachment handling and citation/retrieval behavior. |
| Proposals and reviews | Full suite covers their generation, editing, export, orchestration and failure paths with controlled model responses. |
| Sanitization and fallback | Full suite covers sanitization gates, malformed responses and Claude/Gemini fallback with simulated external services. |
| ClickUp and maintenance | Full suite includes the existing real pipeline checks, shared inventory, references, refresh, cleanup and concurrency regressions. |
| Slack | Full suite covers Slack handlers, rendering, service authentication, status and alerts with simulated Slack interactions. |
| Schema compatibility | Fresh `chunks.sql` initialization followed by two successful runs of `src.db.migrate`, including existing-table handling. |
| Deployment configuration | Development/server Compose validation and Python error/compilation checks pass. Linux CI includes deployment shell and systemd unit validation. |

The startup smoke disables background connectors and uses local generation
configuration so it does not poll a real workspace or invoke a cloud model.
This validates application assembly and authentication gates; it is not a live
Claude/Gemini or Slack account test. Existing frontend refresh/font warnings
and framework deprecation warnings remain.

## Isolation and reproduction

All local database checks used a disposable `pgvector/pgvector:pg17` container
on loopback port 55439, database `notion_final_test`. Both `DATABASE_URL` and
`TEST_DATABASE_URL` selected it. Test artifacts use temporary directories;
collections and source IDs are isolated and cleaned up. Application databases,
live Notion pages and the server deployment were not changed by this review.

To reproduce after initializing an isolated test database and selecting it in
both database environment variables, run from `backend/`:

```bash
python -m pytest tests/test_notion_pipeline_integration.py -q -p no:cacheprovider
python -m pytest tests -q -p no:cacheprovider
```

The new integration test requires `auto-embed` on PATH and a running Ollama
with `qwen3-embedding:4b`; it skips when those prerequisites are absent. The
local final run actually executes it. On this Windows workspace, use a new
`--basetemp=../.test-tmp/<unique-directory>` for each run. Linux CI does not
provide Ollama/auto-embed, so real-service tests are complemented by the local
run rather than represented as executed by CI.

For a manual workspace check, upload
[notion-ingestion-probe.txt](fixtures/notion-ingestion-probe.txt) to a Done page
in an allowed database and use the [server guide](notion-server-deployment.md).
Verify the integration's workspace and the page's direct parent database:
the user's VM investigation found a mismatched allowlist, despite a valid token
and a running worker. A health check alone cannot establish workspace coverage.

## Limits on the merge recommendation

Passing this review establishes the tested behavior; it cannot guarantee every
production scenario. Existing limitations in the
[stress review](notion-stress-review.md) remain: title-derived keys/raw exception
logging can expose private information, unsupported uploads are skipped,
inline/initially empty discussions have coverage gaps, and sensitivity labels
are not per-user authorization. The main branch's documented cloud-generation
and plain-question privacy choices are preserved.

No production load/soak, held-out answer-quality evaluation or live cloud/Slack
credential validation was performed. Merge readiness is conditional on those
documented limits being acceptable for the intended deployment. The PR remains
unmerged so its normal review and merge controls still apply.
