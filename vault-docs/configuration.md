# Configuration reference

Every setting is an environment variable read at import time into a module
constant. There is no settings framework and no configuration file besides
`.env`.

Two example files are the full reference, with a comment per variable and
about 155 variables between them:

- `.env.example` for development
- `.env.server.example` for the VM

This document covers the ones that change behaviour. Where a default is
listed, it is the code default, which may differ from what `docker-compose.yml`
passes. Compose is the second place to look when a container behaves
differently from a host run.

## Where each group is defined

| Group | File |
|---|---|
| Models, generation backends, Claude, Gemini, reviewer limits, metrics | `backend/src/config.py` |
| Accounts, sessions, cookies, CSRF, rate limits, CORS | `backend/src/auth/config.py` |
| ClickUp connector | `backend/src/clickup/config.py` |
| Notion connector | `backend/src/notion/config.py` |
| Weekend sweep | `backend/src/refresh/config.py` |
| Attachment command | `backend/src/attachments/config.py` |
| Slack adapter | `backend/src/slack_app/config.py` |
| Retrieval floor | `backend/src/retrieve/hybrid_retriever.py` |
| Generation budget | `backend/src/generation/service.py` |
| Logging | `backend/src/logging_config.py` |

## Core

| Variable | Default | Required | What it controls |
|---|---|---|---|
| `DATABASE_URL` | `postgresql://vault:vault_secret@localhost:5432/vault_db` | Yes | Every store. Compose builds it from the `POSTGRES_*` variables |
| `OLLAMA_HOST` | `http://localhost:11434` | Yes | Ollama base URL. Compose sets `http://host.docker.internal:11434` |
| `EMBEDDING_MODEL` | `qwen3-embedding:4b` | Yes | Query and chunk embeddings. Changing it invalidates the index |
| `EMBEDDING_STORAGE_DIMENSION` | `2560` | Yes | Must match the `halfvec` column width in the schema |
| `GENERATION_BACKEND` | `claude` | Yes | Who writes a plain answer: `claude` or `ollama`. A typo stops startup |
| `GENERATION_MODEL` | `qwen3:8b` | No | The Ollama model, when the backend is `ollama` |
| `GENERATION_MAX_TOKENS` | `4096` | No | Answer budget. `0` means no ceiling. Reaches Ollama only |
| `LOCAL_GENERATION_BACKEND` | `claude` | No | Who writes a command answer and reads an attachment. Anything but `claude` falls back to Ollama silently |
| `CLAUDE_COMMAND` | `claude` | Yes, in the default setup | How the CLI is found. Use an absolute path when `PATH` is not inherited |
| `CLAUDE_MAX_CONCURRENCY` | `3` | No | Claude subprocesses at once, process-wide. The VM uses 1 |
| `TAVILY_API_KEY` | empty | No | The web fallback. Without it the fallback degrades and says so |
| `GEMINI_API_KEY` | empty | No | Backup model when a Claude call fails |
| `GEMINI_MODEL` | `gemini-3.5-flash` | No | The backup model id |
| `RETRIEVAL_MIN_SEMANTIC_SCORE` | `0.52` | No | Cosine floor on the corpus only. Calibrated; see the retrieval baseline |
| `LOG_LEVEL` | `INFO` | No | Level for the application loggers |
| `LOG_DIR` | `backend/logs` | No | Rotating log file location. `/app/logs` in the container |
| `METRICS_ENABLED` | `true` | No | Prometheus listener and timing subscription |
| `METRICS_HOST`, `METRICS_PORT` | `127.0.0.1`, `9101` | No | The metrics socket. The host must be a literal loopback address |

## Accounts and sessions

| Variable | Default | What it controls |
|---|---|---|
| `AUTH_ENFORCE` | `1` | Whether `/api/ask`, `/api/upload`, `/api/review` and the proposal routes require a session. `0` is a development escape hatch and the deploy preflight refuses it |
| `AUTH_ALLOWED_EMAIL_DOMAINS` | empty | Who may sign up. Empty refuses every signup, which is what an unconfigured deployment should do |
| `AUTH_COOKIE_SECURE` | `1` | The session cookie over HTTPS only. Local development sets `0` deliberately |
| `AUTH_COOKIE_NAME`, `AUTH_COOKIE_DOMAIN`, `AUTH_COOKIE_SAMESITE` | see `auth/config.py` | Cookie shape. `SameSite=none` requires the secure flag |
| `AUTH_CSRF_COOKIE_NAME`, `AUTH_CSRF_HEADER_NAME` | see `auth/config.py` | The double-submit CSRF pair |
| `AUTH_SESSION_IDLE_MINUTES` | `720` | Idle timeout |
| `AUTH_SESSION_ABSOLUTE_HOURS` | `168` | Hard session lifetime |
| `AUTH_MAX_SESSIONS_PER_USER` | `10` | Concurrent sessions kept per account |
| `AUTH_LOCKOUT_THRESHOLD`, `AUTH_LOCKOUT_MINUTES` | `5`, see config | Failed sign-ins before lockout, and how long it lasts |
| `AUTH_LOGIN_MAX_PER_EMAIL`, `AUTH_LOGIN_MAX_PER_IP`, `AUTH_LOGIN_WINDOW_MINUTES` | see config | Login rate limits |
| `AUTH_SIGNUP_MAX_PER_IP`, `AUTH_SIGNUP_WINDOW_MINUTES` | see config | Signup rate limits |
| `AUTH_PASSWORD_CHANGE_MAX_PER_ACCOUNT`, `AUTH_PASSWORD_CHANGE_MAX_PER_IP` | see config | Change-password rate limits |
| `AUTH_ARGON2_TIME_COST`, `AUTH_ARGON2_MEMORY_KIB`, `AUTH_ARGON2_PARALLELISM` | `2`, `19456`, `1` | Argon2id parameters |
| `AUTH_CORS_ORIGINS`, `CORS_ALLOWED_ORIGINS` | empty | Origins allowed for credentialed requests. Unused when the backend serves the UI |
| `AUTH_REQUIRE_HTTPS`, `AUTH_HSTS_MAX_AGE` | see config | Transport hardening |
| `AUTH_TRUST_FORWARDED_FOR`, `AUTH_TRUSTED_PROXY_COUNT` | off | Whether to believe `X-Forwarded-For`, and how many hops |
| `AUTH_BOOTSTRAP_ADMIN` | see config | The first-admin behaviour |
| `AUTH_APP_BASE_URL` | see config | Base URL used in generated links |

There is no email in the product, so there is no address verification and no
reset link. A forgotten password is reset by an administrator with
`python -m auth.reset_password <email>`.

## Sanitization

| Variable | Default | What it controls |
|---|---|---|
| `SANITIZER_DETECTOR` | `auto` | `encoder` uses GLiNER or fails; `generative` uses `SANITIZER_MODEL` through Ollama; `auto` picks the encoder when its weights are present. The deploy preflight requires `encoder` |
| `SANITIZER_MODEL` | `qwen3:8b` | The local model for the generative detector. Never Claude |
| `SANITIZER_CLIENT_NAMES_FILE` | unset | One client name per line. The only defence against a client named like a tool or an ordinary word. The backend warns at startup when it is empty |
| `SANITIZER_MAX_CONCURRENT` | `2` | Detections at once. Higher values have run the container out of memory |
| `SANITIZER_TORCH_THREADS` | see code | Torch thread split between detector slots |
| `HF_HOME` | see Dockerfile | Where the GLiNER weights are cached. The image caches them at build time with `HF_HUB_OFFLINE=1` |

## ClickUp connector

The full list is in `backend/src/clickup/config.py`. The ones that matter most:

| Variable | Default | What it controls |
|---|---|---|
| `CLICKUP_SYNC_ENABLED` | off | Whether the poll runs at all |
| `CLICKUP_SOURCE` | `clickup` in code, `gateway` in Compose and on the VM | Read through the read-only Forge mirror or the ClickUp API |
| `VAULT_GATEWAY_URL`, `VAULT_GATEWAY_KEY` | unset | The gateway endpoint and key. A gateway key pointed at the ClickUp API is refused at startup |
| `CLICKUP_TOKEN`, `CLICKUP_TEAM_ID` | unset | Direct ClickUp credentials |
| `CLICKUP_BLOCKED_SPACE_IDS` | a safe default in code | Spaces never read. Operations is blocked by default because it holds HR and billing data. An empty value falls back to the default; only the literal `none` switches it off |
| `CLICKUP_BLOCKED_LIST_NAMES`, `CLICKUP_BLOCKED_LIST_IDS` | see config | Lists never read |
| `CLICKUP_ALLOWED_LIST_IDS` | unset | Restricts the poll to named lists. Dangerous with a `--full` backfill: everything outside the allowlist is pruned |
| `CLICKUP_FINISHED_STATUSES` | `done` | Which status counts as finished and therefore indexable |
| `CLICKUP_REFERENCE_SPACE_IDS`, `CLICKUP_TEMPLATE_SPACE_IDS`, `CLICKUP_RESTRICTED_SPACE_IDS` | see config | Spaces admitted at any status, labelled boilerplate, or labelled restricted |
| `CLICKUP_SUPPORTED_EXTENSIONS` | see config | Which uploads are indexed. Anything else readable becomes a reference instead |
| `CLICKUP_DOCS_ENABLED` | on | List ClickUp Docs as references. Docs are never indexed |
| `CLICKUP_MIN_EVIDENCE_TIER` | label rather than drop | The rule-based evidence tier threshold |
| `CLICKUP_POLL_INTERVAL_SECONDS`, `CLICKUP_MAX_TASKS_PER_POLL`, `CLICKUP_MAX_INGESTS_PER_POLL` | see config | Poll pacing and per-pass ceilings |
| `CLICKUP_MISSING_RUNS_BEFORE_DELETE`, `CLICKUP_MISSING_HOURS_BEFORE_DELETE`, `CLICKUP_MAX_DELETE_FRACTION` | `3`, `72`, `0.05` | The deletion policy |
| `CLICKUP_COLLECTION`, `CLICKUP_COMMENT_COLLECTION` | `clickup_internal`, `clickup_comments` | Collection names inside the shared tables |

## Notion connector

`backend/src/notion/config.py` mirrors the ClickUp list file for file:
`NOTION_SYNC_ENABLED`, `NOTION_TOKEN` or `NOTION_API_ACCESS_TOKEN`,
`NOTION_ALLOWED_PARENT_IDS`, `NOTION_BLOCKED_PARENT_IDS`,
`NOTION_COLLECTION` (`notion_internal`), `NOTION_COMMENT_COLLECTION`
(`notion_comments`), the same poll ceilings and the same deletion policy.
`NOTION_COLLECTION` must differ from `CLICKUP_COLLECTION`, and startup refuses
it otherwise.

## Weekend freshness sweep

| Variable | Default | What it controls |
|---|---|---|
| `REFRESH_ENABLED` | off | The sweep, and with it the ClickUp and Notion cleanups and the session purge |
| `REFRESH_DAYS` | `4,5` | Which days it runs. Monday is 0 |
| `REFRESH_START_HOUR`, `REFRESH_END_HOUR` | see config | The window |
| `REFRESH_COLLECTIONS` | see config | Which collections are swept |
| `REFRESH_MAX_CHECKS_PER_RUN`, `REFRESH_MAX_REINDEX_PER_RUN`, `REFRESH_DELAY_SECONDS` | see config | Pacing |
| `REFRESH_MISSING_RUNS_BEFORE_DELETE`, `REFRESH_MISSING_HOURS_BEFORE_DELETE`, `REFRESH_MAX_DELETE_FRACTION` | `3`, `72`, `0.05` | The deletion policy |
| `REFRESH_REINDEX_UNPRIMED` | off | Re-index documents that have no stored hash instead of priming them. Far more expensive |
| `REFRESH_CURSOR_NAME` | see config | The row in `sync_cursors` that remembers the last swept day |

## Attachment command

| Variable | Default | What it controls |
|---|---|---|
| `ATTACHMENTS_ENABLED` | `1` in development, `0` on the VM | Whether `/attachment` answers at all |
| `ATTACHMENT_MAX_BYTES`, `ATTACHMENT_MAX_CHARS` | see config | Download and read ceilings per file |
| `ATTACHMENT_WINDOW_CHARS`, `ATTACHMENT_WINDOW_OVERLAP` | `5000`, `300` | How a file is read window by window |
| `ATTACHMENT_READER_MODEL`, `ATTACHMENT_READER_MAX_TOKENS`, `ATTACHMENT_ANSWER_MAX_TOKENS` | see config | The reader and writer budgets |
| `ATTACHMENT_USER_AGENT`, `ATTACHMENT_CONNECT_TIMEOUT_SECONDS` | see config | Fetch behaviour |

## Reviewer and proposal builder

| Variable | Default | What it controls |
|---|---|---|
| `REVIEW_GENERATION_BACKEND`, `REVIEW_GENERATION_MODEL` | follow `GENERATION_BACKEND` | Who writes the reviewer synthesis |
| `PROPOSAL_GENERATION_BACKEND`, `PROPOSAL_GENERATION_MODEL` | follow `GENERATION_BACKEND` | Who writes proposal sections |
| `REVIEW_MAX_FILES` | `50` | Upload count ceiling |
| `REVIEW_MAX_FILE_BYTES` | 25 MB | Per-file ceiling |
| `REVIEW_MAX_TOTAL_BYTES` | 100 MB | Per-request ceiling |
| `REVIEW_MAX_ARCHIVE_ENTRIES`, `REVIEW_MAX_ARCHIVE_RATIO` | `200`, `100` | Zip bomb guards |

## Slack adapter

| Variable | Required | What it controls |
|---|---|---|
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` | Yes | Socket Mode credentials |
| `SLACK_SLASH_COMMAND` | No, defaults to `/vault` | The command name |
| `VAULT_API_URL` | Yes | Where the adapter reaches the API |
| `VAULT_SERVICE_TOKEN_FILE`, `VAULT_SLACK_TOKEN_HASH_FILE` | Yes | The service token and the hash the API checks it against |
| `VAULT_REQUEST_TIMEOUT_SECONDS`, `VAULT_MAX_CONCURRENT` | No | Adapter pacing |
| `VAULT_ALERT_WEBHOOK` | No | Where failures and health transitions are posted |

## Front end

Build-time only, read by Vite:

| Variable | Default | What it controls |
|---|---|---|
| `VITE_API_TARGET` | `http://localhost:8000` | Dev-server proxy target for `/api` |
| `VITE_APP_VERSION` | `0.1.0-docker` in Compose | Version string shown in the UI |
| `VITE_USE_POLLING` | unset | File-watch polling, needed for a bind mount from a Windows host |
| `FRONTEND_DIST_DIR` | `frontend/dist` | Backend-side override for where the built UI is served from |
