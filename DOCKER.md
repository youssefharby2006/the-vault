# Docker Setup -- The Vault

Run the full stack locally with one command. Works on Windows (x86_64) and Mac (Apple Silicon ARM64).

Ollama runs directly on your host machine (not in Docker) so it can use your GPU/Metal acceleration. The Docker containers reach it via `host.docker.internal`.

## Prerequisites

1. **Docker Desktop** installed and running
   - Windows: [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/)
   - Mac: `brew install --cask docker` or download from the link above
2. **Ollama** installed and running on your machine. It serves the embedding
   model only: Claude writes every answer (2026-09-11), so no generation model
   is needed.
   - Mac: `brew install ollama` then `ollama serve`
   - Windows: download from [ollama.com](https://ollama.com)
3. Pull the embedding model before starting Docker:

```bash
ollama pull qwen3-embedding:4b
```

   `qwen3:8b` is only needed if you set `GENERATION_BACKEND=ollama` or
   `LOCAL_GENERATION_BACKEND=ollama` in `.env`.

4. **No conflicting ports** -- make sure 5173, 8000, 5432, and 5050 are free

## Quick start

```bash
# 1. Clone the repo and cd into it
cd The-Vault

# 2. Create your local env file from the template
cp .env.example .env

# 3. Make sure Ollama is running
ollama serve

# 4. The bind-mounted log directory has to exist first, or Docker creates it
#    root-owned and you cannot read the logs from the host. It is gitignored,
#    so a fresh clone will not have it.
mkdir -p backend/logs

# 5. Start everything (in another terminal)
docker compose up --build
```

Wait for all services to report healthy, then open:

| Service    | URL                              | Purpose                  |
|------------|----------------------------------|--------------------------|
| Frontend   | http://localhost:5173             | The Vault chat UI        |
| Backend    | http://localhost:8000/api/health  | FastAPI health check     |
| pgAdmin    | http://localhost:5050             | PostgreSQL GUI           |
| Ollama     | http://localhost:11434            | Running on your host     |

## Connecting to PostgreSQL via pgAdmin

1. Open http://localhost:5050
2. The server "The Vault (local)" is pre-configured (auto-loaded from `pgadmin-servers.json`)
3. When prompted for a password, enter: `vault_secret` (or whatever you set `POSTGRES_PASSWORD` to in `.env`)

## Common commands

```bash
# Start in background (detached)
docker compose up -d --build

# View logs for a specific service
docker compose logs -f backend

# Stop everything
docker compose down

# Stop and remove all data (volumes)
docker compose down -v

# Rebuild a single service after changing its Dockerfile
docker compose build backend
docker compose up -d backend
```

## Live code reloading

Both the backend and frontend mount source code as volumes:

- **Backend**: edit files in `backend/src/` -- uvicorn auto-reloads
- **Frontend**: edit files in `frontend/src/` -- Vite HMR updates the browser instantly

No rebuild needed for code changes. Only rebuild if you change dependencies (`pyproject.toml` or `package.json`).

## Environment variables

All configuration is in `.env` (copied from `.env.example`). Key variables:

| Variable                         | Default        | Description                           |
|----------------------------------|----------------|---------------------------------------|
| `OLLAMA_PORT`                    | `11434`        | Port your local Ollama listens on     |
| `OLLAMA_REQUEST_TIMEOUT_SECONDS` | `1000`         | Timeout for Ollama generation calls   |
| `POSTGRES_USER`                  | `vault`        | PostgreSQL username                   |
| `POSTGRES_PASSWORD`              | `vault_secret` | PostgreSQL password                   |
| `POSTGRES_DB`                    | `vault_db`     | PostgreSQL database name              |
| `LOG_LEVEL`                      | `INFO`         | Backend log level                     |
| `ANTHROPIC_API_KEY`              | none           | Required in Docker. The graph spawns `claude -p`, and the container has the CLI but not your login. Running the backend on the host instead uses your own Claude Code session and needs no key. |
| `TAVILY_API_KEY`                 | none           | Required for the external path only   |

### ClickUp ingestion

Off unless `CLICKUP_SYNC_ENABLED` is set, so a container that inherits a stray
token still does not start reaching out to a SaaS.

| Variable                        | Default              | Description                              |
|---------------------------------|----------------------|------------------------------------------|
| `CLICKUP_SYNC_ENABLED`          | off                  | `1` starts the poller inside the API      |
| `CLICKUP_TOKEN`                 | none                 | Read-only token, sent raw (no `Bearer`)   |
| `CLICKUP_TEAM_ID`               | none                 | Workspace id                              |
| `CLICKUP_ALLOWED_LIST_IDS`      | all lists            | Comma separated. See the warning below    |
| `CLICKUP_POLL_INTERVAL_SECONDS` | `900`                | Nobody is waiting on this                 |
| `CLICKUP_MAX_TASKS_PER_POLL`    | `0` (no cap)         | Finished tasks one poll may look at       |
| `CLICKUP_MAX_INGESTS_PER_POLL`  | `0` (no cap)         | Documents one poll may chunk and embed    |
| `CLICKUP_COLLECTION`            | `clickup_internal`   | Kept apart from `external_evidence`       |
| `CLICKUP_DOCS_ENABLED`          | `1`                  | Every ClickUp Doc as an `/attachment` reference; never indexed |

The two per-poll caps are off by default: counts per poll are unbounded by ruling, so one poll
looks at every finished task that changed and rebuilds every document that
needs it. They exist for a deployment that wants to trade freshness for load.
Looking at a finished task costs one request and one hash comparison, and
almost every task in a poll window is unchanged, because ClickUp's
`date_updated` moves whenever anybody comments, reassigns or logs time, so
bounding that saves little; when set and reached, the poll says so in the log.
Rebuilding a document costs chunking and embedding against the same Ollama
serving live answers, which is the one worth bounding if anything is. Reaching
it freezes the cursor, which is what makes the deferred tail get re-read on the
next poll rather than skipped past.

Set `CLICKUP_ALLOWED_LIST_IDS`. Left empty it reads every list, including the
admin and time-tracking buckets ("Meetings & Communication", "Project
Administration", "Billing & Reporting") that close every week across every
client and carry no knowledge. Indexed, they arrive in retrieval as a wall of
near-identical chunks competing with real answers, and they are expensive to
remove once embedded.

Run one poll by hand, without waiting fifteen minutes:

```bash
docker compose exec backend python -m src.clickup
```

The incremental path asks for tasks updated after a stored cursor, so a task
that finished *before* that cursor was first written is invisible to it however
many polls run. Thirty-four eligible documents sat unindexed for exactly that
reason. `--full` reads from zero and reaches them:

```bash
docker compose exec backend python -m src.clickup --full --max-ingests 100
```

It cannot rewind the cursor, because the watermark only ever advances, so a full
pass leaves the poller where it already was or ahead of it. Worth running once
after changing `CLICKUP_ALLOWED_LIST_IDS`, since widening the scope admits tasks
that closed long ago.

Full list in `.env.example`, and the connector's own notes are in
`backend/src/clickup/README.md`.

### Before pointing it at a real workspace

* **Restart the backend after pulling a schema change.** The container applies
  every file in `backend/src/db/` on each start (`entrypoint.sh` runs
  `python -m src.db.migrate`), and every file is safe to re-run. The live
  reload does not, so after a pull that touches a `db/*.sql` file:

  ```bash
  docker compose up -d --build backend
  ```

  Skipping it shows up as a poll that fails with `CheckViolation` or a missing
  column, not as a quiet difference.

* **The token's ClickUp account decides what everyone can read.** The Vault has
  no per-person permissions: every task, attachment and Doc the token's account
  can see is readable by every signed-in Vault user. Give The Vault its own
  ClickUp account that sees only what every user is allowed to see, and keep
  private spaces (HR, finance, contracts) out of that account's reach in
  ClickUp itself. That is stronger than `CLICKUP_BLOCKED_LIST_IDS`, which only
  stops The Vault reading a list, for everyone.

* **ClickUp Docs** are listed on every poll and opened live by `/attachment`,
  never indexed. A Doc in a blocked or non-allowed list is left out like that
  list's tasks; a Doc in a folder, a space or the workspace belongs to no list
  and is always recorded. `CLICKUP_DOCS_ENABLED=0` stops the listing.

* **Where ClickUp text goes.** With `LOCAL_GENERATION_BACKEND=claude` (the
  default) the `/clickup`, `/comments` and `/attachment` text goes to Claude
  sanitized: the GLiNER encoder in the image replaces client, person, project
  and brand names with placeholders first, and the answer gets the real names
  back. If the encoder cannot load, nothing is sent and the backend logs an
  ERROR on start. The weights are downloaded once when the image is built, so
  the first build needs internet; `LOCAL_GENERATION_BACKEND=ollama` keeps the
  text on this machine.

## The Vault sends no email

There is no SMTP configuration, no App Password and no OAuth2 grant, because
there is nothing to send. Address verification and password reset were the only
things that needed mail, and both are gone.

Two consequences worth knowing before somebody hits them:

* **An account works the moment it is created.** Signing up is not signing in,
  but there is nothing to confirm in between.
* **A forgotten password needs an administrator.** There is no reset link. Set a
  new Argon2 hash on the row in `users` directly, or delete the account and let
  the person sign up again, which is usually simpler.

A lockout after repeated wrong passwords still clears itself after
`AUTH_LOCKOUT_MINUTES`, so being locked out is not the same problem and needs
nobody's help.

## Troubleshooting

**"Ollama connection refused" in backend logs**
- Make sure `ollama serve` is running on your host machine before starting Docker.
- Verify it's reachable: `curl http://localhost:11434/api/tags`
- On Linux, `host.docker.internal` may not resolve by default. The `extra_hosts` entry in `docker-compose.yml` handles this, but if it still fails, set `OLLAMA_HOST` in `.env` to your machine's LAN IP.

**Port already in use**
- Change the port in `.env`, e.g., `FRONTEND_PORT=3000`

**Slow first build on Apple Silicon**
- All images (`python:3.13-slim`, `node:22-slim`, `postgres:17-alpine`) support `linux/arm64` natively. No emulation overhead.

**`relation "ingested_documents" does not exist`**
- The schema files under `/docker-entrypoint-initdb.d/` run **only when the
  postgres volume is created**. A database that already existed before
  `inventory.sql` was added never saw it. Apply it by hand; it is idempotent:

  ```bash
  docker compose exec -T postgres psql -U vault -d vault_db < backend/src/db/inventory.sql
  ```

- The same applies to any future change to `chunks.sql`. `docker compose down -v`
  recreates the volume and reruns all three, at the cost of the whole index.

**`relation "users" does not exist`, or every sign-in returns 503**
- Same cause. `auth.sql` was added after `chunks.sql` and `inventory.sql`, so a
  database created before it has no account tables and the API cannot resolve
  or create a session. Apply it by hand; it is idempotent:

  ```bash
  docker compose exec -T postgres psql -U vault -d vault_db < backend/src/db/auth.sql
  ```

**`relation "conversations" does not exist`, or the sidebar says it could not
load your chats**
- The backend applies `auth.sql` and `conversations.sql` on every start, so this
  should not happen. When it does, the migration failed and said why in the
  backend log:

  ```bash
  docker compose logs backend | grep -i schema
  ```

- To run it by hand without restarting:

  ```bash
  docker compose exec backend python -m src.db.migrate
  ```

- On a database created before those files existed, the same script migrates
  `conversations.user_id` from `text` to `uuid` and adds the foreign key to
  `users`. That is safe because nothing had ever written a row to `conversations`
  or `messages`. If it raises on the cast, stop: it means something did, and the
  rows need looking at before the migration runs again.

- The corpus schema (`chunks.sql`) is **not** applied automatically. It is the
  one file that needs the pgvector extension, and running it on every boot would
  add a startup failure mode in exchange for nothing.

**Every signup is refused with "accounts are not open"**
- `AUTH_ALLOWED_EMAIL_DOMAINS` is empty, which refuses everything by design. Set
  it to the company's mail domains in `.env` and restart the backend.
  `/api/health` reports this as `signup_open: false`.

**The backend refuses to start: "Auth configuration is unusable"**
- `config.validate()` runs before anything else, so a deployment that cannot
  protect a session never reaches the point of serving one. The message names
  every problem it found. The common one is `AUTH_EMAIL_BACKEND=console`
  together with `AUTH_COOKIE_SECURE=1`: secure cookies mean HTTPS means this is
  not somebody's laptop, and the console sender writes sign-in links into the
  log. Configure an SMTP relay, or set `AUTH_COOKIE_SECURE=0` if this really is
  a development machine.

**Signed in, but /api/ask returns 403**
- The `X-CSRF-Token` header is missing or does not match the session. It is
  compared against a hash stored on the session row, not against the cookie, so
  a stale token from a previous session fails. Reload the page.

**ClickUp sync never runs**
- `/api/health` reports `clickup_sync` as `running`, `enabled-but-stopped`, or
  `disabled`. `enabled-but-stopped` is the one worth chasing: it means the token
  check failed at startup and the reason is in the backend log.
- Nothing indexed and no errors usually means the list allowlist excludes
  everything, or no task has reached a status whose type is `closed`.

**Backend can't reach Postgres**
- The `DATABASE_URL` is assembled from your `.env` values. Make sure `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` match.
