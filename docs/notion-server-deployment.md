# Running the Notion pipeline on the server

This guide uses the existing deployment in [the VM plan](vm-mvp-deployment-plan.md):
PostgreSQL and Ollama run in `compose.server.yml`; the API runs **on the host**
as `vault-api.service`. The API starts the Notion polling loop. No additional
Notion container, cron job or permanent service is needed.

## What users get

The connector indexes eligible page bodies and supported uploaded PDF, Word,
TXT and Markdown files. `/notion What is our onboarding process?` searches only Notion;
`/notion <page URL> Summarize this page` narrows the question to one page.
`/comments <page URL> What did people decide?` reads indexed discussions.
The comments command also supports ClickUp discussions. External links can
appear through `/attachment` when the shared attachment feature is enabled.

Edits replace indexed versions. Rechecks pick up discussions whose changes
do not change the page's edit timestamp. Cleanup eventually withdraws pages
confirmed missing or inaccessible. Export imports can seed missing page
bodies without replacing live documents or removing their resources.

## Prerequisites and deployment

1. Complete the base VM deployment, including PostgreSQL schema initialization,
   Ollama's embedding model, the backend environment and `auto-embed` on the
   service PATH (`/usr/local/bin:/usr/bin:/bin`). The standard deployment checks
   these dependencies and applies the application schemas. Notion uses the
   shared inventory, `clickup_chunks`, `task_comments` and `task_attachments`;
   there is no separate Notion database.
2. Create a Notion integration with the read capabilities needed for content,
   comments and user information. Share only the intended pages/databases
   with it. Supply its secret in `NOTION_TOKEN`; no write capability is needed.
3. Edit `/srv/vault/.env.server`, using [.env.server.example](../.env.server.example)
   as the template. Keep the filled file private (`chmod 600`) and outside Git.
   A root `.env` or `.env.notion` in the checkout does **not** configure this
   service. Values are read at process startup; restart after changing them.
4. Deploy a ref containing the connector using the normal deployment command,
   as the deployment user. After this PR merges, that ref is `origin/main`:

   ```bash
   bash /srv/vault/repo/ops/deploy.sh origin/main
   ```

   Before merge, use the reviewed PR branch ref instead. Do not deploy an older
   main and expect Notion settings to enable code it does not contain.

The deployment links each release's ingestion directories, including `locks`,
to `/srv/vault/shared/ingestion/`. Live sync, export and cleanup share a
filesystem maintenance lock. Run every manual job from `/srv/vault/current`,
as `vault`, so it uses those same directories. A competing job defers; inspect
its report and retry later. This supports one server with a shared filesystem;
it is not a distributed lock for independent servers.

## Initial environment settings

Start with polling disabled while checking credentials and scope:

```dotenv
NOTION_SYNC_ENABLED=0
NOTION_TOKEN=REPLACE_WITH_INTEGRATION_SECRET
NOTION_ALLOWED_PARENT_IDS=REPLACE_WITH_DATABASE_ID
NOTION_BLOCKED_PARENT_IDS=
NOTION_FINISHED_STATUSES=done,complete,completed,published,active
NOTION_COMMENTS_ENABLED=1
NOTION_POLL_INTERVAL_SECONDS=900
NOTION_MAX_REQUESTS_PER_MINUTE=150
NOTION_RECHECK_ENABLED=1
NOTION_RECHECK_PER_POLL=0
NOTION_CLEANUP_ENABLED=1
NOTION_CLEANUP_ON_SCHEDULE=1
```

Replace the database placeholder with actual comma-separated database IDs,
or deliberately leave **both** scope lists empty to ingest all shared pages.
With either list configured, only **direct database children** qualify.
Nested pages, standalone pages and unknown parent types are excluded; a
parent page ID does not enable its children. Blocked databases win over allowed
ones. Sharing a database with the integration and allowing its ID are separate
requirements. Pages with a Status property must match the configured names;
pages without one do not need a status.

The following existing server settings are also used:

| Variable | Server value / purpose |
|---|---|
| `DATABASE_URL` | Full `postgresql://vault:<password>@127.0.0.1:5432/vault_db`; match the database credentials. systemd does not expand `${POSTGRES_PASSWORD}`. |
| `OLLAMA_HOST` | `http://127.0.0.1:11434`; host service reaches the published container port. |
| `EMBEDDING_MODEL` | `qwen3-embedding:4b`; must already be pulled in Ollama. |
| `EMBEDDING_DIMENSION` | Ingestion defaults to `2560`; must match the model and database vectors. |
| `EMBEDDING_STORAGE_DIMENSION` | Existing retrieval setting, `2560`; changing this alone does not change ingestion dimensions. |
| `OLLAMA_REQUEST_TIMEOUT_SECONDS` | Server template uses `600`. |
| `ATTACHMENTS_ENABLED` | Template defaults to `0`; set `1` for external reference discovery and `/attachment`. Shared with ClickUp. Does not control indexing supported uploaded files. |
| `LOCAL_GENERATION_BACKEND` | Template uses `claude`: Notion answers use the sanitizing gate before cloud generation, with optional configured Gemini fallback. `ollama` requires a local generation model and enough memory. |
| `SANITIZER_DETECTOR`, `HF_HOME`, `HF_HUB_OFFLINE` | Keep the base server's encoder configuration and cached weights. The normal service startup checks this gate. |
| `TZ`, `REFRESH_DAYS`, `REFRESH_START_HOUR`, `REFRESH_END_HOUR` | Cleanup window; template uses `Africa/Cairo`, `4,5` (Friday/Saturday), `0`, `24`. |

The source-specific `/notion` route does not itself guarantee local-only answer
generation: `LOCAL_GENERATION_BACKEND` decides the writer. Embeddings use Ollama.
Sensitivity labels are metadata, not per-user access controls. Integration
sharing and database scope must match the content this application's users
are allowed to retrieve.

## First run and enabling the background loop

Keep `NOTION_SYNC_ENABLED=0` for a controlled first pass. If the API was already
polling, restart it after disabling polling. Run this transient systemd job;
it loads the same environment file without copying secrets into arguments:

```bash
sudo systemd-run --wait --pipe --collect --unit=vault-notion-manual \
  --uid=vault --gid=vault \
  --property=WorkingDirectory=/srv/vault/current/backend \
  --property=EnvironmentFile=/srv/vault/.env.server \
  --setenv=PATH=/usr/local/bin:/usr/bin:/bin \
  --setenv=HOME=/home/vault \
  --setenv=PYTHONPATH=/srv/vault/current/backend/src \
  /srv/vault/current/backend/.venv/bin/python -m src.notion --full
```

Explicit CLI runs work even while automatic polling is disabled. Inspect the
printed report and any `error:` lines; the current CLI can exit successfully
while its report contains errors or a deferred operation. A successful process
exit alone is not evidence of a successful sync. Correct errors and retry.

Once the intended pages are indexed, change `NOTION_SYNC_ENABLED=1` and run:

```bash
sudo systemctl restart vault-api
sudo systemctl status vault-api --no-pager
curl --fail http://127.0.0.1:8000/api/health
sudo journalctl -u vault-api -n 100 --no-pager
```

Check `notion_sync` is running and `notion_retriever_loaded` is true in health,
then try `/notion` with a known indexed page in the authenticated UI. Health
reports worker availability, not the success or completeness of its last pass;
inspect the sync report/logs too. The first background pass begins on startup;
subsequent passes wait the polling interval after the previous work completes.
Do not share raw logs publicly: document keys can contain titles and some
exception logging still needs privacy hardening.

## Maintenance and changes to scope

Use the same transient command above, replacing the final `--full` with:

| Arguments | Effect |
|---|---|
| No arguments | One incremental poll, including enabled rechecks. |
| `--full` | Discover all eligible shared pages, ignoring the live edit cursor. Unchanged documents can still be skipped. |
| `--cleanup` | Check known pages for confirmed absence and apply guarded cleanup. |
| `--from-export /srv/vault/shared/notion-export` | Seed missing bodies from a readable export directory; preserve existing live bodies, files, comments and references. Uses a separate cursor. |
| `--max-ingests 20` | Optional rebuild budget checked between pages, so one page can exceed it by producing several documents. |

For a manual job that must run immediately, temporarily disable automatic
polling and restart the API, run the job, then re-enable polling and restart.
Otherwise the maintenance lock can defer either run. Do not remove active lock
files to bypass exclusion.

After changing allow/block lists, run a live `--full` pass and inspect its
removal/error counts. Rechecks also revisit known pages outside the edit
window. Readable pages that leave scope lose indexed bodies, uploaded files,
comments and references, even if new comment/reference ingestion is disabled.
Unreadable pages follow confirmed-missing cleanup. An export cannot apply this
withdrawal. Disabling polling stops future work; it does not delete the index.

Scheduled cleanup runs through the Notion polling loop once per eligible
window day. `REFRESH_ENABLED=0` disables the separate corpus refresh, not Notion
cleanup. The Notion loop, cleanup switch and schedule switch must all be on.
Deferred, stopped or failed runs remain due for retry.

By default a page must be confirmed missing on three runs spanning at least
72 hours. Transport errors, malformed responses and ambiguous 404s are not
deletion evidence. A sweep that exceeds the 5% page-deletion ceiling removes
nothing. This can block even one deletion in a small index; inspect the source
and report before adjusting the threshold. Scope/status withdrawal during
ordinary sync has a separate removal budget and does not use that 5% ceiling.

## Optional configuration reference

Defaults below are the code defaults; the example above explicitly chooses
150 requests/minute for pacing instead of the unlimited default. Leave identity
and collection settings unchanged once populated unless planning a migration.

| Variable | Default | Purpose |
|---|---|---|
| `NOTION_API_ACCESS_TOKEN` | Empty | Alias used only when `NOTION_TOKEN` is empty. |
| `NOTION_API_BASE` | `https://api.notion.com/v1` | API endpoint. |
| `NOTION_VERSION` | `2022-06-28` | Pinned API shape; changing it requires compatibility work. |
| `NOTION_COLLECTION` | `notion_internal` | Body/upload collection. |
| `NOTION_COMMENT_COLLECTION` | `notion_comments` | Discussion collection. |
| `NOTION_SENSITIVITY` | `client-confidential` | Default metadata label; source labels can override it. |
| `NOTION_MIN_PAGE_CHARS` | `0` | Minimum rendered body length; empty pages still produce no body document. |
| `NOTION_MAX_DOCUMENT_CHARS` | `500000` | Skip oversized bodies/files/threads, retaining the previous version; `0` removes the ceiling. |
| `NOTION_MAX_ATTACHMENT_BYTES` | `26214400` | Per-download byte ceiling (25 MiB). |
| `NOTION_SUPPORTED_EXTENSIONS` | `pdf,docx,docm,dotx,dotm,txt,md` | Parsed uploaded formats. |
| `NOTION_MIN_PARSED_CHARS` | `0` | Minimum nonempty parsed file length. |
| `NOTION_IGNORED_COMMENT_AUTHORS` | Empty | Comma-separated names, case insensitive. |
| `NOTION_MIN_COMMENT_CHARS` | `0` | Minimum nonempty discussion length. |
| `NOTION_RECHECK_ENABLED` | `1` | Revisit indexed pages, including for new discussions. |
| `NOTION_RECHECK_PER_POLL` | `0` | `0` rechecks all; a positive budget reduces work but delays coverage. |
| `NOTION_MAX_REQUESTS_PER_MINUTE` | `0` | `0` means no pacing ceiling; 429/Retry-After handling still applies. |
| `NOTION_MAX_INGESTS_PER_POLL` | `0` | Unlimited by default; positive budgets are checked between pages. |
| `NOTION_MAX_REMOVALS_PER_POLL` | `0` | Ordinary sync removal budget; `0` is unlimited. |
| `NOTION_MISSING_RUNS_BEFORE_DELETE` | `3` | Required consecutive confirmed-missing observations. |
| `NOTION_MISSING_HOURS_BEFORE_DELETE` | `72` | Minimum time spanning those observations. |
| `NOTION_MAX_DELETE_FRACTION` | `0.05` | Cleanup page-deletion fraction ceiling; `0` disables this guard. |
| `NOTION_FORGET_REMOVED_AFTER_DAYS` | `90` | Retention for removed reference rows; `0` retains them indefinitely. |
| `NOTION_CURSOR_NAME` | `notion` | Live watermark identity. |
| `NOTION_EXPORT_CURSOR_NAME` | `notion_export` | Export watermark identity. |
| `NOTION_CLEANUP_CURSOR_NAME` | `notion_cleanup` | Last completed scheduled cleanup day. |
| `NOTION_REQUEST_TIMEOUT_SECONDS` | `30` | API request timeout. |
| `NOTION_DOWNLOAD_TIMEOUT_SECONDS` | `120` | Uploaded-file request timeout. |

`NOTION_SYNC_ENABLED` defaults off; comments and both cleanup switches default
on. The default polling interval is 900 seconds, with an effective minimum of
60 seconds. `NOTION_MAX_PAGES_PER_POLL` and `--max-pages` were removed: discovery
must traverse all timestamp ties to avoid permanently missing pages. Use the
existing rebuild budget and request pacing to manage load.

## Troubleshooting and limits

- **No background worker:** confirm this release contains the connector,
  `NOTION_SYNC_ENABLED=1`, a configured token and a restarted API. Health can
  remain available even if the Notion worker could not start.
- **Missing pages:** verify integration sharing, database scope, Status names,
  direct-parent restrictions and skip/error reports. Then run `--full`.
- **Missing new discussions:** keep rechecks enabled. Inline discussions and
  initially empty page discussions have known coverage gaps.
- **Embedding failures:** check Ollama model availability, dimensions, timeout,
  `auto-embed` availability and writable shared ingestion directories.
- **Cleanup deferred or ceiling reached:** inspect the report; wait for the
  running maintenance job, or investigate missing-page evidence before
  changing deletion settings.

Linked Google documents are not automatically indexed. Unsupported Notion
uploads are skipped rather than stored as references to expiring download
URLs. See [the stress review](notion-stress-review.md) and
[baseline review](notion-ingestion-baseline-review.md) for remaining feature
and privacy gaps. Validation uses mocked Notion responses and disposable
PostgreSQL; it does not certify live workspace coverage or production load.
