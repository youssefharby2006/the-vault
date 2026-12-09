# The Vault on the Proxmox VM: MVP deployment plan

> For the combined main application, use [VM integration testing](vm-integration-testing.md).
> It covers required login, service-token Slack authentication, schema setup,
> offline sanitizer provisioning, and the optional integration switches.
> The original setup details below describe the earlier deployment.

Original plan: 2026-09-08, targeting `deploy`. The integration branch now defaults
to `origin/main`. Use an explicit candidate ref until its PR has merged.

Companion files: [compose.server.yml](../compose.server.yml),
[.env.server.example](../.env.server.example),
[ops/vault-api.service](../ops/vault-api.service),
[ops/bootstrap.sh](../ops/bootstrap.sh), [ops/deploy.sh](../ops/deploy.sh),
[ops/backup.sh](../ops/backup.sh),
[ops/health-monitor.sh](../ops/health-monitor.sh).

## 1. What gets deployed

```text
Employee laptop (on the tailnet)
  browser opens one URL             (https://vault.<tailnet>.ts.net)
    /       the compiled React UI, served by the API from frontend/dist
    /api/*  the API on the same origin (POST /api/ask, SSE)
  see docs/frontend-serving.md; this replaced the Vercel UI on 2026-09-13
        |
        v  Tailscale Serve on the VM: private HTTPS, tailnet-only
  127.0.0.1:8000  systemd unit vault-api
        |            uvicorn from /srv/vault/current, running as user vault
        |-- /usr/local/bin/claude   pinned CLI, reads /home/vault/.claude,
        |                           the SAME login your SSH session uses
        |-- 127.0.0.1:11434         vault-ollama container, qwen3-embedding:4b
        |-- 127.0.0.1:5432          vault-postgres container, pgvector
        `-- Tavily API              external search when the corpus is thin
```

The split is deliberate. The two heavy, stateful, boring pieces are
containers. The one piece that needs a human-owned credential is a host
process, deployed as an immutable release directory.

| Decision | Why |
|---|---|
| Backend on the host under systemd | Your interactive `claude` sits in a full clone with git history and the plan, which is the review workflow this VM exists for. Inside a container it would see only the copied `src/` tree. |
| One login, two binaries | `~/.claude` is shared, so there is a single sign-in. The service runs a pinned CLI at an absolute path, so your own interactive use cannot change what production executes. See section 3. |
| Releases, not pull-in-place | The new virtualenv is built beside the running one. A failed sync never touches production, and rollback is a symlink rename onto a virtualenv that already exists. |
| Postgres and Ollama stay containers | They need no credential of their own, they are pinned by immutable Linux amd64 image digest, and their state is a named volume. |
| `GENERATION_BACKEND=claude` | `/api/ask` starts at the `plan` node, which is Claude Code, so Claude is required either way. Making it the writer too removes the only CPU-heavy model from the MVP. |
| Ollama still runs | Retrieval embeds the question with `qwen3-embedding:4b`. The stored vectors are 2560-dim from that model, so it cannot be swapped without re-embedding the corpus. |
| Containers publish on `127.0.0.1` | The backend reaches them across host loopback. Neither is reachable from the tailnet or the LAN. |
| Corpus moves as a `pg_dump` | `backend/json_embeddings` is empty on the dev machine. The data exists only in the local Docker Postgres volume, about 378 MB. |
| ~~Frontend on Vercel, API called directly~~ SUPERSEDED 2026-09-13 | Vercel's edge cannot reach a tailnet, so a Vercel rewrite of `/api` is impossible. The browser is on the tailnet, so it calls the VM. Replaced by the row below. |
| The API serves the built UI | One origin: no CORS, one Serve mapping, the UI versioned with its API. See [frontend-serving.md](frontend-serving.md). |
| Tailscale Serve, not Funnel | Serve gives a real certificate and keeps the API tailnet-only. |
| One uvicorn worker, no `--reload` | Startup opens one long-lived Postgres connection, and Claude concurrency is a process-level semaphore. |

Memory plan against the 12 GB VM:

| Component | Ceiling | Typical | Enforced by |
|---|---|---|---|
| vault-ollama, embedding model resident | 5 GB | 3 GB | `mem_limit` |
| vault-api, uvicorn plus one `claude` | 2.5 GB | 1 GB | systemd `MemoryMax` |
| vault-postgres | 1.5 GB | 0.6 GB | `mem_limit` |
| OS, Docker, Tailscale, your SSH `claude` | | 1 GB | |
| Headroom | | about 2 GB | |

### On-disk layout

```text
/srv/vault/
  repo/                     the clone, only ever used to produce releases
  releases/<sha>/           one immutable export per deployed commit, with
                            its own .venv built at that final path
  current -> releases/<sha> the live release; systemd points only at this
  shared/                   everything that must survive a deploy
    logs/                   LOG_DIR, symlinked from each release
    ingestion/              the five working directories, symlinked likewise
    transfer/               where the corpus dump lands
    backups/                nightly dumps
    deployed-versions.txt   what is actually running, written by every deploy
  .env.server               secrets, 0600, outside every release
```

Three releases are kept. Rollback relinks `current` and restarts, with no
network and no dependency resolution.

### Residual exposure

`ProtectHome` is off, because Claude Code refreshes its token in the home
directory and sharing that login is the point. The reachable files therefore
include the deploy key, the Claude session, and the environment file with the
Tavily key and database password. `ProtectSystem=strict` makes everything
else read-only, including the release directory itself.

**Verify before the demo whether the service's `claude -p` calls have tool
access.** `claude/process_manager.py` builds its command line as the binary
plus `-p` and passes no restricting flags. The external search path fetches
arbitrary web pages and feeds them into a Claude call, which is the realistic
injection route. If tools are enabled by default in print mode, restricting
them for the service's invocations matters more than any systemd directive
here. That is a small change to how the command line is built, and it is
tracked as an open item in section 15 rather than assumed.

## 2. VM prerequisites

Already there: Docker plus Compose, sudo without password, Tailscale. Verify
the LXC specifics first:

```bash
docker info --format '{{.Driver}} {{.CgroupVersion}}'   # want overlay2 and 2
docker run --rm hello-world
ls -l /dev/net/tun                                      # tailscaled needs it
tailscale status --self
free -h; nproc; df -h /
```

If the storage driver is `vfs`, every image layer is copied in full and the
60 GB disk fills fast. Ask the manager to enable `nesting=1` on the LXC and
back it with directory or ext4 storage, then reinstall Docker. Do not deploy
on `vfs`.

Cgroup v2 matters more than usual, because `MemoryMax` in the unit and
`mem_limit` in the compose both depend on it. In an unprivileged LXC the
controllers may not be delegated. After the first start, confirm
`systemctl show vault-api -p MemoryMax` reports a number rather than
`infinity`. If it says `infinity`, no memory ceiling is real and a runaway
Ollama can take Postgres down with it.

```bash
sudo apt update && sudo apt install -y git curl jq build-essential
```

## 3. Host runtime, and the two Claude binaries

Three things run on the host and all three are deployment surface, so all
three are pinned.

**uv**, which brings its own Python 3.13 so the Debian system Python is never
touched:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc && . ~/.bashrc
uv --version
```

**Node 22**, needed by `auto-embed`, which `ingestion_pipeline/chunk.py`
shells out to when the external search path indexes a fetched page:

```bash
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
sudo npm install -g @seifkhaled/auto-embed@1.2.5
```

**Claude Code, installed twice on purpose.** This is the single most important
detail on the page, so it gets the reasoning in full.

The service resolves its CLI on every request. If it resolved `claude` through
PATH into your home directory, then an interactive session that auto-updated
itself would silently change production, with no deploy, no restart and no
commit. A release that alters the stream-JSON shape or a flag would break
`ClaudeParser` mid-demo, and git would show nothing. So:

```bash
# The service's copy: pinned, system-wide, absolute path in .env.server.
sudo npm install -g @anthropic-ai/claude-code@2.1.234
/usr/local/bin/claude --version

# Your copy: floats freely, updates when it likes.
curl -fsSL https://claude.ai/install.sh | bash        # ~/.local/bin/claude
```

Both read `~/.claude`, so there is still exactly one login. The unit's `PATH`
deliberately excludes `/home/vault/.local/bin`, and `ops/deploy.sh` refuses to
deploy unless `CLAUDE_COMMAND` is an absolute path to an executable file.

Sign in once, from your own session:

```bash
claude                     # first run: /login, paste the code from your laptop
claude auth status
/usr/local/bin/claude -p "Reply with exactly: OK"    # the service's binary
```

The second command proves the pinned binary shares the session. No
`ANTHROPIC_API_KEY` anywhere. Upgrading the service's CLI is a deliberate
`npm install -g @anthropic-ai/claude-code@<version>` followed by a smoke test,
and every deploy records the version it saw in
`shared/deployed-versions.txt`.

## 4. Repository, layout and environment

```bash
sudo mkdir -p /srv/vault && sudo chown "$USER":"$USER" /srv/vault
git clone git@github.com:OmarElgaafary/The-Vault.git /srv/vault/repo
bash /srv/vault/repo/ops/bootstrap.sh
nano /srv/vault/.env.server
```

`bootstrap.sh` creates `releases/`, `shared/` and its subdirectories, and
copies the environment template into place at mode 600. It also installs and
enables (but does not start) `vault-api.service`, so the first deployment can
start it. It is idempotent.

In `.env.server` replace `POSTGRES_PASSWORD` with `openssl rand -hex 24`, set
`TAVILY_API_KEY`, and **retype the same Postgres password inside
`DATABASE_URL`**. It appears twice because systemd's `EnvironmentFile` does
not expand `${VARIABLES}`, unlike Docker Compose. The deploy script refuses to
run when the two disagree, which is the failure this would otherwise produce
as an opaque connection error.

The unit assumes the deploy user is `vault` at `/home/vault`. If yours differs,
change `User=`, `Group=`, `Environment=HOME=` and the `.claude` entry in
`ReadWritePaths` in [ops/vault-api.service](../ops/vault-api.service).

The repository is private, so cloning needs a read-only deploy key:
`ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""`, then add the public key
under the repository's Deploy keys on GitHub.

## 5. First start

### 5.1 Backing services and the first release

```bash
cd /srv/vault
# The first deploy builds releases/<sha>, links current, starts the compose
# services and health-gates the unit. It fails cleanly if anything is missing.
bash /srv/vault/repo/ops/deploy.sh origin/main
```

Since PR #31, `main` is the release source and `deploy` is retired; see
[deploying-from-main.md](deploying-from-main.md).

`bootstrap.sh` installed the systemd unit without starting it. The deployment
now validates the Compose file, starts the backing services, applies pending
database migrations, activates the release and starts the unit. Follow the
one-shot model download on the first run:

```bash
docker compose --env-file /srv/vault/.env.server \
  -f /srv/vault/current/compose.server.yml logs -f ollama-models
curl -s http://127.0.0.1:8000/api/health | jq
```

The first start pulls the embedding model, about 3 GB. `ollama-models` exits
when the pull finishes. Until section 6 the database has zero chunks, so
`graph_ready` is true but answers cite nothing.

### 5.2 The three failures worth knowing in advance

**`claude` not found.** The unit sets its own `PATH`, and it excludes your
home directory on purpose. If `CLAUDE_COMMAND` is wrong the symptom is
specific and confusing: retrieval keyword expansion degrades silently, because
`hybrid_retriever` swallows the failure by design, while the `plan` node fails
outright and `/api/ask` returns a service error. Check with:

```bash
sudo -u vault /usr/local/bin/claude --version
sudo -u vault /usr/local/bin/claude -p "Reply with exactly: OK"
```

**Read-only filesystem errors.** `ProtectSystem=strict` means anything written
outside `ReadWritePaths` raises `EROFS`. The release directory is read-only by
design; the log and ingestion directories are symlinks into `shared/`, which
is writable. If a new feature writes somewhere else, the journal says so.

**A stale `current` symlink after manual fiddling.** The unit has
`AssertPathExists=/srv/vault/current` so it refuses to start rather than
failing obscurely. `ls -l /srv/vault/current` shows what is live.

### 5.3 Verify the shared login

This is the property the architecture was chosen for, so check it explicitly:

```bash
ls -la /home/vault/.claude
cat /srv/vault/shared/deployed-versions.txt
```

When the session eventually expires, run `claude` in your own SSH session,
re-login, and the running service picks up the refreshed token from the same
directory. No restart, no container exec, no second credential.

## 6. Moving the database from the dev machine over SSH

The corpus is 16,097 rows in `document_chunks` (16,096 in `hubspot_docs` plus
one stray `notion_internal` test row) and `ingestion_manifest`. The local
database also carries auth, ClickUp and Notion tables from other branches;
`main` neither creates nor reads them, so dump only what `main` uses.

On the Windows machine, with local Docker running:

```powershell
docker exec vault-postgres pg_dump -U vault -d vault_db -Fc `
  -t document_chunks -t ingestion_manifest -f /tmp/vault-corpus.dump
docker cp vault-postgres:/tmp/vault-corpus.dump .\vault-corpus.dump
Get-FileHash .\vault-corpus.dump -Algorithm SHA256
scp .\vault-corpus.dump vault@vault:/srv/vault/shared/transfer/
```

The hostname `vault` resolves through MagicDNS. Expect roughly 150 MB
compressed. On the VM:

```bash
cd /srv/vault
sha256sum shared/transfer/vault-corpus.dump    # compare with the Windows hash
COMPOSE=(docker compose --env-file /srv/vault/.env.server
         -f /srv/vault/current/compose.server.yml)

"${COMPOSE[@]}" exec postgres pg_restore -U vault -d vault_db \
  --no-owner --no-privileges --clean --if-exists /transfer/vault-corpus.dump
"${COMPOSE[@]}" exec postgres psql -U vault -d vault_db \
  -c "delete from document_chunks where collection = 'notion_internal'" \
  -c "select collection, count(*) from document_chunks group by 1"
sudo systemctl restart vault-api
```

`--clean --if-exists` drops the empty tables the init script created and
recreates them from the dump, HNSW index included. Rebuilding that index over
2560-dim half vectors takes a few minutes on 4 cores, which is what
`maintenance_work_mem=256MB` in the compose is for. The restart is required
because the retriever holds one Postgres connection for the process lifetime.

Both ends run pgvector 0.8.6 on PostgreSQL 17, so the dump restores directly.
If the dev image is ever upgraded first, dump with the newer `pg_dump` and
restore into the same or a newer server, never an older one.

## 7. Smoke test and showcasing with Claude Code

```bash
curl -s http://127.0.0.1:8000/api/health | jq .status          # "ok"
curl -N -s -X POST http://127.0.0.1:8000/api/ask \
  -H 'content-type: application/json' \
  -d '{"question": "How do I create a custom object in HubSpot?"}'
```

The SSE stream carries `stage`, `sources`, `token` and `done` events. Per-stage
timing lines land in `/srv/vault/shared/logs/` as JSON (`embedding`,
`claude_call`, `claude_queue`, `startup`), which is the fastest way to explain
latency to a stakeholder: grep for the trace id shown in the stream.

The review workflow is where the host arrangement pays off. Run `claude` in
`/srv/vault/repo`, which is a full clone with history, paste a question's log
lines or SSE output, and ask it to critique the answer against the cited
chunks. Same session the API just used, nothing to authorise separately.

`/api/review` and `/api/upload` exist, but the reviewer's sanitizer calls
Ollama with `qwen3:8b`, which is not pulled in the MVP. Leave those endpoints
out of the demo until section 11.

## 8. Tailscale Serve: HTTPS for the browser

The Vercel page is HTTPS, so the API must be HTTPS too or the browser blocks
it as mixed content. Serve provides a real certificate.

1. Tailscale admin console, DNS tab: enable MagicDNS and HTTPS certificates.
   Note the tailnet name, `tailXXXX.ts.net`.
2. On the VM:

```bash
sudo tailscale serve --bg 8000
tailscale serve status         # prints https://vault.tailXXXX.ts.net
curl -s https://vault.tailXXXX.ts.net/api/health | jq .status
```

3. Tag the VM `tag:vault-server` and merge this into the policy file:

```json
{
  "tagOwners": { "tag:vault-server": ["autogroup:admin"] },
  "grants": [
    { "src": ["autogroup:member"], "dst": ["tag:vault-server"], "ip": ["tcp:443"] },
    { "src": ["autogroup:admin"],  "dst": ["tag:vault-server"], "ip": ["tcp:22"] }
  ]
}
```

Serve configuration persists across reboots. Nothing needs opening on the host
firewall, because uvicorn binds `127.0.0.1` and both containers publish on
loopback.

The API has no login of its own on `main`: there is no session check.
Tailnet membership is the authentication for the MVP. Say that out loud in the
demo rather than letting it be discovered. Since 2026-09-13 CORS is off by
default and a browser write from another site is refused
([frontend-serving.md](frontend-serving.md), section 3), so a page outside the
tailnet cannot make an employee's browser spend a run.

## 9. Vercel frontend (SUPERSEDED 2026-09-13)

Superseded by [frontend-serving.md](frontend-serving.md): the API now serves
the compiled UI itself at `https://vault.<tailnet>.ts.net/`, built by
`ops/deploy.sh` into every release. Kept for the record. A Vercel deployment
would additionally need its origin in `CORS_ALLOWED_ORIGINS`, because CORS is
no longer `*` and cross-site writes are refused.

### 9.1 One code change

`frontend/src/lib/api.ts` line 6 hard-codes `/api`. Make it env-driven with a
fallback so local dev and the Vite proxy keep working:

```ts
export const API_BASE = (
  import.meta.env.VITE_API_BASE_URL ?? "/api"
).replace(/\/+$/, "");
```

`review-api.ts` imports the same constant, so nothing else changes. Add
`frontend/vercel.json` so React Router deep links resolve:

```json
{ "rewrites": [{ "source": "/(.*)", "destination": "/index.html" }] }
```

### 9.2 Project settings

| Setting | Value |
|---|---|
| Git repository | `OmarElgaafary/The-Vault`, production branch `main` |
| Root Directory | `frontend` |
| Framework | Vite, build `npm run build`, output `dist` |
| Node | 22 |
| Env `VITE_API_BASE_URL` | `https://vault.tailXXXX.ts.net/api`, Production and Preview |
| Env `VITE_APP_VERSION` | `0.1.0-vm` |
| Ignored Build Step | `git diff --quiet HEAD^ HEAD -- .` so backend-only commits do not rebuild |
| Deployment Protection | Vercel Authentication, on. The shell is otherwise public even though the API is not. |

`npm run build` runs `tsc -b`, which passes on `main`. The two font files
`frontend/README.md` names are not committed; the UI falls back to system
fonts without them.

### 9.3 Why it works

The page origin is `vercel.app` and the API origin is `ts.net`, so every
`POST /api/ask` is cross-origin with a preflight. The backend already answers
it: `CORSMiddleware` with `allow_origins=["*"]`, GET and POST, and the client
sends no cookies. SSE streams through Serve unchanged. Vercel is never in the
request path, so its function timeouts do not apply. Tightening later means
replacing `["*"]` with the Vercel origin from an env var.

## 10. CI/CD

Principle: GitHub proves the commit is good, the VM builds a release from it
and health-gates the swap. There is no image to build, so the gate has to be
strong where it is.

### 10.1 CI gates

[.github/workflows/cicd.yml](../.github/workflows/cicd.yml) runs frontend
lint, typecheck and build, plus backend static checks and tests. The backend
job provisions PostgreSQL with pgvector, applies the baseline schema and
migrations, and validates Compose, shell scripts and systemd units.

### 10.2 Automatic deployment

The same workflow deploys pushes to `main` after both CI jobs pass. It joins
the tailnet, connects to the VM as `vault`, updates the checkout to the tested
commit, and invokes `ops/deploy.sh` with that exact SHA. It skips superseded
commits and serializes deployment jobs without canceling an active deploy.

Follow [continuous-deployment.md](continuous-deployment.md) for the GitHub
`production` environment, OAuth secrets, Tailscale network and SSH rules,
and VM prerequisites. Leave required reviewers and wait timers disabled for
fully automatic deployment. Frontend and backend share this release.

### 10.3 What a deploy actually does

[ops/deploy.sh](../ops/deploy.sh):

1. Takes a non-blocking `flock` so two deployments cannot manipulate
   `current` concurrently. It then refuses to run on a `CHANGE_ME`, an
   unpinned container image, a password mismatch between `POSTGRES_PASSWORD`
   and `DATABASE_URL`, a missing systemd unit, or a `CLAUDE_COMMAND` that is
   not an absolute path to an executable.
2. Fetches, resolves the ref to a commit, and exports it with `git archive`
   into `releases/<sha>`, a clean tree with no git metadata.
3. Symlinks the five ingestion working directories and the log directory into
   `shared/`, so in-flight state survives the swap.
4. Builds the virtualenv inside the new release with `uv sync --frozen`.
   **The running service is untouched to this point**, so a resolver failure
   is a non-event.
5. Validates and starts the backing services and transactionally applies each
   previously unseen `backend/src/db/migrations/NNNN_name.sql`, recording it
   in `vault_schema_migrations`. Migrations must remain backward-compatible
   with the previous release because database rollback is forward-only.
6. Renames `current` onto the new release. `ln -sfn` unlinks before it
   creates, so the script uses `mv -T`, which is one atomic rename.
7. Restarts the unit, with explicit error handling so a failed Compose or
   systemd command cannot be reported as a successful deployment.
8. Polls `/api/health` up to 30 times, with a 15-second request timeout and
   five-second pauses, requiring `status == "ok"` and no explicit `frontend: false`.
   The total wait includes request time, not just the pauses.
   For the Claude backend this now runs `claude auth status`, not merely an
   executable-path check.
9. The previous complete release is recorded before activation. On success, writes
   `shared/deployed-versions.txt` with the Claude, uv, Node and Python
   versions actually in use, and retains the live/previous releases and recent history.
10. On activation failure or a handled interruption, attempts to collect the
   last 80 journal lines and reactivate the previous complete release, then checks
   its health. Reusing its virtualenv avoids dependency resolution, but activation
   still depends on Compose services, database compatibility, and startup checks.
   Recovery can fail; inspect its result in the journal.

`bash ops/deploy.sh --rollback` does the same swap on demand.

### 10.4 Frontend CD

`ops/deploy.sh` builds the React UI into the same immutable release as the
API. The API serves it from `frontend/dist`, so the VM deployment updates
both together. Vercel is no longer part of production deployment.

### 10.5 A change end to end

1. A PR opens. Frontend and backend CI run; deployment is skipped.
2. Merge to `main`. CI runs again on the resulting commit.
3. After both jobs succeed, Deploy production connects over Tailscale SSH.
4. The VM skips a superseded commit or updates its clean checkout to the
   tested SHA and builds the API and UI release.
5. The deploy script applies migrations, activates the release, checks
   health, and attempts rollback if activation or health fails.

`chunks.sql` still initializes an empty data directory. Changes to an existing
database go in a new, forward-only migration such as
`backend/src/db/migrations/0002_add_column.sql`; the deploy applies each file
once before switching the API release.

## 11. Enabling Ollama generation later

1. In `.env.server`: `PULL_GENERATION_MODEL=1`, `OLLAMA_MEM_LIMIT=9g`,
   `OLLAMA_MAX_LOADED_MODELS=2`, `GENERATION_BACKEND=ollama`.
2. Bring the compose up to pull `qwen3:8b`, about 5 GB, then
   `sudo systemctl restart vault-api`. Claude still runs `plan`,
   `evaluate_internal` and `external_review`; only the final answer moves.
3. With both models resident the box sits near 9.5 GB of 12. With
   `OLLAMA_MAX_LOADED_MODELS=1` it swaps per request instead, costing roughly
   20 seconds a question. Neither is comfortable.
4. Expect 2 to 4 tokens per second on 4 cores. If that is unacceptable, use
   `qwen3:4b`, or point `OLLAMA_HOST` at Ollama on the Mac mini over the
   tailnet, which is where the product is meant to run anyway.
5. `/api/review` and the upload sanitizer come alive at the same time, because
   both use `SANITIZER_MODEL=qwen3:8b`.

Reverting is the same variables back plus a restart.

## 12. Observability

Proportionate to two containers, one service and one endpoint.

**Level 0, in place and enough for the demo:**

- `systemctl status vault-api` and `docker compose ps` are the dashboard.
- `journalctl -u vault-api -f` for the service, `docker compose logs -f` for
  the containers. Container logs rotate at 10 MB by 5. Cap the journal with
  `SystemMaxUse=500M` in `/etc/systemd/journald.conf`.
- The application's own timing lines in `shared/logs/` give per-stage latency,
  Claude queue wait and embedding time per request. More useful than any
  generic metric for explaining a slow answer.
- `shared/deployed-versions.txt` answers "did anything change" when behaviour
  shifts without a deploy. Host dependencies are deployment surface now.
- `systemd-cgtop` and `docker stats --no-stream` against the ceilings in
  section 1. Confirm `MemoryMax` is a number, not `infinity`.

**[ops/health-monitor.sh](../ops/health-monitor.sh), five minutes of setup for
the failure that actually matters.** An expired Claude session leaves the
process up, systemd green, retrieval working, and every question failing. No
container or process metric catches it; `/api/health` does. The script alerts
only on a transition, so it is quiet, and posts to a Slack webhook when
`VAULT_ALERT_WEBHOOK` is set.

```bash
sudo tee /etc/systemd/system/vault-health.service >/dev/null <<'EOF'
[Unit]
Description=The Vault health check
[Service]
Type=oneshot
User=vault
ExecStart=/usr/bin/bash /srv/vault/current/ops/health-monitor.sh
EOF

sudo tee /etc/systemd/system/vault-health.timer >/dev/null <<'EOF'
[Unit]
Description=Check Vault health every five minutes
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload && sudo systemctl enable --now vault-health.timer
```

**Level 1, built: Prometheus, Grafana and Node Exporter.** The API exports its
own metrics on a loopback listener, `127.0.0.1:9101`; Node Exporter runs under
systemd on `127.0.0.1:9100`; Prometheus and Grafana run as their own Compose
project, `compose.observability.yml`, with host networking so they can reach
those loopback addresses; Grafana is published on tailnet port 8443 through a
second Serve mapping. Memory ceilings add about 1.25 GiB. Install, operation and
how the Compose file works: [ops/observability/SETUP.md](../ops/observability/SETUP.md).

This replaces an earlier sketch of Level 1 that would not have worked as
written: it pointed a bridge-networked Prometheus at
`host.docker.internal:8000`, which cannot reach a service bound only to the
host's `127.0.0.1`. cAdvisor and a PostgreSQL exporter were left out to keep
the footprint small and are not installed. It sends no alerts, so the health
timer above stays the alerting path.

## 13. Backups and failure safety

**What holds state:** the `postgres_data` volume, `/srv/vault/.env.server`,
`/home/vault/.claude`, and `ollama_data`, which is re-downloadable.

**Nightly logical backup** with [ops/backup.sh](../ops/backup.sh), which dumps
through the container so `pg_dump` always matches the server, checks the
archive with `pg_restore --list`, restores it into a disposable database,
queries `document_chunks`, drops that database, and only then retains the
backup. It prunes past 14 days into `shared/backups/`. A dump that fails either
verification is removed.

```bash
sudo tee /etc/systemd/system/vault-backup.service >/dev/null <<'EOF'
[Unit]
Description=The Vault nightly database backup
[Service]
Type=oneshot
User=vault
ExecStart=/usr/bin/bash /srv/vault/current/ops/backup.sh
EOF

sudo tee /etc/systemd/system/vault-backup.timer >/dev/null <<'EOF'
[Unit]
Description=Run the Vault backup nightly
[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
RandomizedDelaySec=300
[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload && sudo systemctl enable --now vault-backup.timer
```

Each dump is about 150 MB, so 14 of them is roughly 2 GB.

**Off-VM copy.** A backup only on the VM does not survive the laptop dying.
Pick one: the manager schedules a weekly Proxmox `vzdump` of the LXC, or a dev
machine pulls the latest dump nightly over the tailnet with `scp`. Encrypt
`.env.server` and the Claude session directory before either leaves the VM, or
keep them in the team password manager and never copy them.

**Restore drill**, once, right after the first backup. An untested backup is a
hope.

```bash
COMPOSE=(docker compose --env-file /srv/vault/.env.server
         -f /srv/vault/current/compose.server.yml)
"${COMPOSE[@]}" exec postgres createdb -U vault vault_restore
"${COMPOSE[@]}" exec -T postgres pg_restore -U vault -d vault_restore \
  --no-owner < /srv/vault/shared/backups/vault-LATEST.dump
"${COMPOSE[@]}" exec postgres psql -U vault -d vault_restore \
  -c 'select count(*) from document_chunks'
"${COMPOSE[@]}" exec postgres dropdb -U vault vault_restore
```

**Failure behaviour built in:**

- `Restart=always` with `RestartSec=5` on the API; `restart: unless-stopped`
  on both containers; Docker and the unit enabled at boot.
- `MemoryMax=2500M` on the unit and `mem_limit` on the containers, so a
  runaway in one cannot drag the others into swap.
- `KillMode=control-group` so `claude` subprocesses die with the service
  instead of surviving a restart as orphans holding memory.
- The API starts even when Postgres is down and reports degraded rather than
  refusing to boot, which keeps `/api/health` answering for the monitor.
- The 4 GB swap is a cushion for the embedding model load, not a plan. If
  `free -h` shows steady swap use, lower `OLLAMA_MEM_LIMIT`.
- Disk: 60 GB against roughly 3 GB of images, 3 to 8 GB of models, 0.5 GB of
  database, 2 GB of backups, and three releases at about 400 MB each.
- Reboot test after the first deploy: `sudo reboot`, then
  `systemctl status vault-api`, `docker compose ps`, `tailscale serve status`,
  `curl /api/health`.

## 14. Order of work

| Step | Section | Done when |
|---|---|---|
| 1 | 2 | overlay2, `/dev/net/tun` present, cgroup v2 limits apply |
| 2 | 3 | both `claude` binaries answer and share one login |
| 3 | 4, 5.1 | containers healthy, `current` links a release, `/api/health` is `ok` |
| 4 | 5.2, 5.3 | the three known failure modes checked, shared login verified |
| 5 | 6 | `document_chunks` count is 16,096 |
| 6 | 7 | `curl /api/ask` streams a cited answer |
| 7 | 8 | `https://vault.<tailnet>.ts.net/api/health` answers from a laptop |
| 8 | [frontend-serving](frontend-serving.md) | `https://vault.<tailnet>.ts.net/` asks a question end to end |
| 9 | 12 | health timer installed and alerting on a transition |
| 10 | 13 | first nightly dump exists, restore drill passed |
| 11 | 10.1 | database-backed tests actually run in CI, skip count drops |
| 12 | 10.2 | a merged PR reaches the VM through the approval gate |
| 13 | 1 | Claude tool access verified and restricted if needed |
| 14 | 11 | Ollama generation, when the API-key situation is settled |

Test the rollback deliberately at step 12 by deploying a commit you know is
broken, then `bash ops/deploy.sh --rollback`. A rollback that has never run is
not a rollback.

## 15. Sure, assumed, open

**Sure.** `/api/ask` on `main` needs Claude Code before anything else, so the
session is the deployment's single point of failure. The corpus exists only in
the dev machine's Postgres volume. The frontend's API base is one constant.
The UI and the API share one origin, and cross-origin writes are refused
unless listed in `CORS_ALLOWED_ORIGINS` (2026-09-13). Dev and server Postgres are
the same pgvector and major version. systemd's `EnvironmentFile` does not
expand variables. The backend CI job currently skips 154 database-backed
tests.

**Assumed.** Docker in the LXC uses overlay2 and delegates cgroup v2
controllers, so both memory ceilings are real. The npm-installed and
natively-installed Claude CLIs share `~/.claude` compatibly; section 3 verifies
this with one command, and if they do not, pin the service's binary by copying
the native install to a versioned path instead. The tailnet permits HTTPS
certificates and Tailscale SSH. The deploy user is `vault` at `/home/vault`.
The production images are pinned to Linux amd64 manifest digests. Updating an
image is a deliberate tag-and-digest change followed by a deployment test.

**Open.** Whether the service's `claude -p` invocations have tool access, and
whether they should be restricted before the external search path is demoed.
Whether stakeholders accept that the MVP has no application login beyond
tailnet membership. Whether Ollama generation should run on this VM at all or
wait for the Mac mini. Who owns the Tailscale ACL change.
