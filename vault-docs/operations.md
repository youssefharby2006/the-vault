# Operations and troubleshooting

Running The Vault and diagnosing it. For releases and the production VM see
[deployment.md](deployment.md).

## External dependencies

| Dependency | Used for | Required |
|---|---|---|
| PostgreSQL 17 with pgvector | Every store: corpus, internal documents, comments, inventory, accounts, conversations | Yes |
| Ollama | Query and chunk embeddings (`qwen3-embedding:4b`), the sanitizer generative fallback, and generation when a backend is set to `ollama` | Yes, for embeddings |
| Claude Code CLI | Planning, evidence evaluation, external review, question splitting, and generation by default | Yes, in the default configuration |
| Tavily | The public web fallback, and the reviewer research step | No |
| Gemini API | Backup when a Claude call fails | No |
| ClickUp gateway (Forge mirror) or ClickUp API | The ClickUp connector | Only when the poll is on |
| Notion API | The Notion connector | Only when the poll is on |
| Slack | The slash-command adapter | Only when Slack is used |

### What happens when each one is unavailable

**PostgreSQL.** The retrievers open their connections during startup, so a
database that is down or unreachable makes `load_models` raise. `startup_error`
is set, `compiled_graph` stays `None`, and every call to `/api/ask` answers
`503 service_unavailable` with "Service is not ready." `/api/health` reports
`status: degraded`, `retriever_loaded: false`, `graph_ready: false` and the
error string. The process does not exit, so it recovers with a restart once the
database is back. A database that comes up but is missing an optional table
degrades narrowly instead: `/comments`, `/clickup`, `/notion` and `/docs` each
log a warning and return nothing, and the plain path is unaffected.

**Ollama.** `QwenOllamaEmbedder.embed_text` raises `RuntimeError` when Ollama
cannot be reached or returns an unusable response. That fails retrieval, which
fails the question: the stream ends with an `error` event and
`Unable to answer right now.` Embeddings are the reason Ollama is required even
though Claude writes the answers. If a generation backend is set to `ollama`,
that path fails the same way and `/api/health` reports `generation: false`.

**Claude CLI.** `ClaudeGeneration.health()` checks that the executable is on
`PATH` and that `claude auth status` succeeds, caching the result briefly, so an
expired login turns `/api/health` to `degraded` rather than leaving it green.
A failing CLI fails a plain question at the `plan` node, before retrieval, with
`Claude exited with code 1` in the log. With `GEMINI_API_KEY` set, the same
prompt goes to Gemini instead and a `stage: backup_model` event tells the user;
without it, the failure is final. Commands degrade differently: a failed
question split answers the questions as typed.

**Tavily.** A missing `TAVILY_API_KEY` raises inside `ExternalSearch.search`,
which `ExternalSearchNode` catches per query. The answer continues from
internal evidence and the browser receives
`stage: external_unavailable` ("Web search is unavailable. Answering from what
the Vault holds.") or `stage: external_partial` when only some queries failed.
A question that needed the web then usually ends with the insufficient-evidence
answer, which is the intended outcome rather than an error.

**Gemini.** Optional. With no key there is no backup and a Claude failure
surfaces exactly as it would have.

**ClickUp gateway or Notion.** Poll failures are counted, never treated as
deletions. A 401, a 5xx or a timeout is an outage; only three confirmed 404s
spanning at least 72 hours can remove a document, and a single pass cannot
remove more than 5 percent of a collection. The poll cursor freezes so the next
run resumes rather than skipping. `/api/health` reports
`clickup_sync: enabled-but-stopped` when the loop was switched on but is not
running, which is the failure worth watching for.

## Health and readiness

`GET /api/health` needs no authentication and reports:

| Field | Meaning |
|---|---|
| `status` | `ok` when the generation backend is healthy and the graph compiled, otherwise `degraded` |
| `generation_backend`, `generation` | Which backend writes answers, and whether it is reachable |
| `backup_model` | The Gemini model, or `null` when no backup is configured |
| `ollama` | Generation health when the backend is Ollama, otherwise `null` |
| `retriever_loaded`, `graph_ready`, `review_graph_ready` | Startup wiring |
| `clickup_retriever_loaded`, `notion_retriever_loaded`, `docs_retriever_loaded`, `comment_retriever_loaded` | Which command corpora are available |
| `clickup_sync`, `notion_sync` | `running`, `enabled-but-stopped`, or `disabled` |
| `refresh_sweep` | `scheduled`, `enabled-but-stopped`, or `disabled` |
| `auth_enforced`, `signup_open` | Whether the answering routes are gated, and whether anyone can still be given an account |
| `attachment_reader`, `attachment_clickup_client` | Whether `/attachment` can answer and whether it can reach ClickUp-hosted files |
| `frontend` | Whether the built UI is being served from this process |
| `startup_error` | The exception string from `load_models`, or `null` |

`GET /api/integrations/slack/status` is the same data reduced to four fields,
behind the Slack service token.

Prometheus metrics are served on a separate loopback socket, not on a route:
`METRICS_HOST` (loopback only) and `METRICS_PORT`, default `127.0.0.1:9101`. A
listener that cannot bind logs at ERROR and the API starts without metrics.

## Logging

**Where.** Console through uvicorn, plus a rotating file at `LOG_DIR/vault.log`
(10 MB, five backups). In the container `LOG_DIR=/app/logs`, bind-mounted to
`backend/logs`. If the directory cannot be opened, file logging is disabled and
the API keeps serving. `LOG_LEVEL` defaults to `INFO`.

**Three line prefixes worth grepping.**

| Prefix | Written by | Holds |
|---|---|---|
| `VaultTiming` | `timing.py` | One JSON payload per measured operation: `trace_id`, `flow`, `event`, `total_ms`, `status`, and event-specific counts |
| `VaultState` | `orchestration/state_logging.py` | A state snapshot after each node, with counts rather than content |
| `VaultQuery` | `orchestration/state_logging.py` | The per-query summary FR-29 asks for: routing decision, answer origin, citation count, per-stage latency |

**Identifiers.** Every request gets a 12-character `trace_id`, bound with
`set_trace(trace_id, flow)` and propagated into async tasks and worker threads.
Flows are `ask`, `review`, `upload`, `startup` and `ingest`; background indexing
reuses the question trace id so the two can be joined. `conversation_id` appears
in the `conversation` SSE event and in the conversation and message rows.

```bash
grep '"trace_id":"9f2ac1"' backend/logs/vault.log
grep VaultTiming backend/logs/vault.log | grep '"event":"claude_call"'
```

`claude_call` lines split `queue_wait_ms` from `execution_ms`, which is the
difference between a slow model and a queued one.

**What is deliberately not logged.** No prompt, no question, no answer, no
document text, no file name, no client name, no exception message. Failures are
identified by exception class; documents by content hash; sizes as counts of
characters. Review stage messages are logged only if the stage is in
`LOGGABLE_REVIEW_STAGES`, because one of them names an uploaded file. Metric
labels are closed sets and never carry a trace id, a user or a question.

## Common problems

**Backend cannot connect to the database.**
Symptom: `/api/ask` returns 503 `service_unavailable`; `/api/health` shows
`graph_ready: false` and a `startup_error`.
Check `DATABASE_URL`, then `docker compose ps postgres` and
`docker compose logs postgres`. In Compose the backend reaches the database at
host `postgres`; on a host-run backend it is `localhost`. Restart the backend
after the database is healthy, because the connections are opened once at
startup.

**Ollama is unavailable.**
Symptom: every question ends with `Unable to answer right now.` and the log
shows `Ollama query embedding failed`.
Check `curl http://localhost:11434/api/tags` and that `qwen3-embedding:4b` is
pulled. From a container, Ollama is `http://host.docker.internal:11434`, which
Compose sets through `OLLAMA_HOST`.

**Claude CLI cannot execute.**
Symptom: questions fail at planning; the log shows a non-zero exit from
`claude`. `/api/health` shows `generation: false`.
Run `claude auth status` as the user that runs the backend. In the container,
`docker compose exec backend claude auth status`, and sign in with
`docker compose exec backend claude auth login`; the login is kept in the
`claude-auth` volume. On Windows, `CLAUDE_COMMAND=claude` resolves `claude.cmd`
or `claude.exe` through `PATHEXT`; set `CLAUDE_COMMAND` to an absolute path if
`PATH` is not inherited.

**External search fails.**
Symptom: a `stage: external_unavailable` or `external_partial` event, and
answers that stop at internal evidence.
Check `TAVILY_API_KEY` and the outbound network. This degrades on purpose and
is not an error state.

**Retrieval returns no results.**
First check there is a corpus: `SELECT count(*) FROM document_chunks;`. If the
count is zero, load the embeddings (see the
[README quick start](../README.md#quick-start)). If the corpus is present but a
specific question returns nothing, the semantic floor may be refusing it:
`RETRIEVAL_MIN_SEMANTIC_SCORE` defaults to 0.52 on the corpus, and an
off-corpus question returning nothing is the designed behaviour, which the
insufficient-evidence answer then reports honestly. The floor is off for the
command corpora. For a command, check the matching `*_retriever_loaded` field
in `/api/health`: a missing table disables that command silently.

**Front end cannot reach the backend.**
In development the Vite dev server proxies `/api` to `VITE_API_TARGET`, default
`http://localhost:8000`. In Compose it is `http://backend:8000`. When the
backend serves the built UI itself, page and API share an origin and no proxy
is involved; `/api/health` then reports `frontend: true`. A cross-origin write
that is refused with 403 is `CrossSiteRequestGuard`: add the origin to
`AUTH_CORS_ORIGINS` or `CORS_ALLOWED_ORIGINS`.

**SSE stream disconnects.**
The server notices through `request.is_disconnected()` and raises
`CancelledError`. Whatever was streamed is persisted as an incomplete turn
marked `client_disconnected`, and the timing line records the query as
`cancelled`. A stream that stops partway through with nothing in the log is
usually a proxy buffering or timing out: the response sets
`Cache-Control: no-cache` and `X-Accel-Buffering: no` for that reason.

**Missing environment variables.**
Most have defaults. The ones that change behaviour by being absent:
`AUTH_ALLOWED_EMAIL_DOMAINS` empty refuses every signup, and startup logs a
warning; `TAVILY_API_KEY` absent disables the web fallback; `GEMINI_API_KEY`
absent disables the backup; `SANITIZER_CLIENT_NAMES_FILE` unset or empty leaves
the client-name list empty and the backend warns at startup;
`CLICKUP_TOKEN` or `VAULT_GATEWAY_KEY` absent stops the poll from starting.
A gateway key pointed at the real ClickUp API is refused at startup by
`config.require_credentials()` rather than failing once per task.

**Signing in is refused or nobody can sign up.**
`/api/health` reports `signup_open`. An empty domain allowlist refuses every
signup by design. A lockout after repeated wrong passwords clears itself after
`AUTH_LOCKOUT_MINUTES`. There is no password reset by email, because there is
no mail in the product: an administrator runs
`python -m auth.reset_password person@example.com` from `backend/src`.

## Routine commands

Container stack:

```bash
docker compose ps
docker compose logs backend -f
docker compose restart backend
docker compose down
```

Schema and data:

```bash
docker compose exec backend python -m src.db.migrate
docker exec vault-postgres psql -U vault -d vault_db -c "SELECT count(*) FROM document_chunks;"
docker exec vault-postgres psql -U vault -d vault_db -c "SELECT collection, count(*) FROM internal_document_chunks GROUP BY collection;"
```

Accounts:

```bash
docker exec vault-postgres psql -U vault -d vault_db -c "SELECT email, role, status, locked_until, last_login_at FROM users ORDER BY created_at;"
docker exec vault-postgres psql -U vault -d vault_db -c "SELECT at, event, email, ip, detail FROM auth_events ORDER BY at DESC LIMIT 40;"
docker exec vault-postgres psql -U vault -d vault_db -c "UPDATE users SET role = 'admin' WHERE email = 'someone@example.com';"
docker exec vault-postgres psql -U vault -d vault_db -c "UPDATE user_sessions SET revoked_at = now() WHERE revoked_at IS NULL AND user_id = (SELECT id FROM users WHERE email = 'someone@example.com');"
```

There is no admin API: promoting, disabling and force-signing-out are done in
SQL.

Background work:

```bash
# from backend/, with PYTHONPATH=src
python -m src.refresh --status          # what the inventory knows, read-only
python -m src.refresh --report          # how the last pass went, read-only
python -m src.clickup --full            # full ClickUp ingest
python -m src.clickup --cleanup         # remove what ClickUp no longer has
python -m src.notion --from-export DIR  # ingest an exported Notion folder
```

See [features/freshness-refresh.md](features/freshness-refresh.md) and
[features/internal-sources.md](features/internal-sources.md) before running any
of these against a real index.
