# PR #31 on the server VM: what changes and what to do

| | |
|---|---|
| PR | [#31](https://github.com/OmarElgaafary/The-Vault/pull/31) "Integrate VM deployment with proposals, ClickUp, and authenticated Slack" |
| Branch | `deploy-main-integration`, now merged with `main` at `c62779f` (auth hardening, admin password reset) |
| Target | `main` |
| Reviewed | 2026-09-15, with the fixes in section 1 applied the same day |
| Final test run | 2026-09-15 on `2cdbf78`, the last code commit; `main` had not moved, so this is the tree that merges. Results in section 8. |
| VM acceptance | **Partial.** `a7e2d4c` was deployed to the VM on 2026-09-15 and served a Slack question under systemd until the external-review failure fixed in `2cdbf78` (section 1). The full guide, `docs/vm-integration-testing.md`, has not been run. |

The VM is assumed to be running a release built from `origin/deploy` at or
before `ebf5dc2`. Check this before starting: `readlink -f /srv/vault/current`
and `cat /srv/vault/shared/deployed-versions.txt`.

---

## 1. What the review changed (2026-09-15)

Found in review, fixed on the branch, each with a test. Nothing here has run
on the VM either.

| Problem | Fix | Where |
|---|---|---|
| Slack could post ClickUp material into a channel: `/vault /clickup ...` ran the command and posted the answer, client names restored, in the channel. Contradicts ADR-004. | The API refuses `/clickup`, `/comments`, `/work` and `/attachment` on the Slack route with a 400 before anything is retrieved; the asker sees the reason privately. The browser path is unchanged. | `api.py` (`SERVICE_COMMANDS_REFUSED`, `_answer`), `test_slack_service_auth.py`, `test_ask_response_modes.py` |
| Code blocks were reformatted: `# comment` became bold, `- flag` became a bullet. | Fenced and inline code are escaped and otherwise untouched; a fence's language tag is dropped; an unclosed fence runs to the end. | `slack_app/render.py`, `test_slack_render.py` |
| `## Setting up a **workflow**` rendered as `*Setting up a *workflow*`. | Stars inside a heading are removed before the heading is bolded. | same |
| Italic showed as bold, tables arrived as raw pipes, the notification preview was raw Markdown. | `*italic*` becomes `_italic_`, `~~x~~` becomes `~x~`, quotes are kept, a table becomes a padded monospace block, the preview is plain words. | same |
| Splitting an answer into 3000-character sections could cut a code block in half, leaving an unbalanced fence. | A fence is one paragraph; one too long to fit is cut and re-fenced per piece. | same |
| External sources looked like internal ones. FR-13 asks for a visible label. | The `source` field is kept; an answer with any external source carries an "Externally sourced" line above it, each such source is marked in the list, and the preview starts with `[External]`. | `vault_client.py`, `render.py`, `test_slack_render.py` |
| Every API error became "could not answer right now" and fired the operator alert, even a refused command. | An `invalid_request` reason is shown to the asker as written, with no alert. Everything else is generic and alerted, as before. | `vault_client.py` (`VaultError.code`), `main.py`, `test_slack_render.py` |
| `slack_ask` edited the request's cached body and called `ask` through the framework's cache. The question was validated twice. | `ask` is a thin route over `_answer`, which both routes call with an explicit body. | `api.py`, `test_slack_service_auth.py` |
| Every deploy recreated the Postgres container: `compose.server.yml` mounted `chunks.sql` from inside the release directory, and that path changes per release. | `deploy.sh` copies the release's `chunks.sql` to `/srv/vault/shared/init/` before `compose up`; the container mounts that directory. `bootstrap.sh` creates it. | `ops/deploy.sh`, `ops/bootstrap.sh`, `compose.server.yml` |
| `/api/health` ran `claude auth status` (up to 10 s) on every call, and the deploy gate gave up after 5 s: a healthy service could roll back. | A passed login check is cached for 60 s (a failed one is not, so a fresh login shows at once). The gate's `curl --max-time` is 15 s. | `claude/generation.py`, `test_claude_generation.py`, `ops/deploy.sh` |
| After a reboot the API's schema step fails until Postgres accepts connections; systemd's default start-rate limit could give up on the unit. | `StartLimitIntervalSec=0` in `[Unit]`; `Restart=always` keeps retrying every 5 s. | `ops/vault-api.service` |
| Two settings main added after the PR was cut were missing from the template. | `AUTH_TRUSTED_PROXY_COUNT=1` and `AUTH_LOCKOUT_THRESHOLD=5`, documented. | `.env.server.example` |
| **Found on the VM after deploying `a7e2d4c`:** a `/vault` question failed with "could not answer right now", and the API journal showed `Graph execution failed` ending in `JSONDecodeError: Expecting value ... (char 0)` from `parse_external_review`. The external-review step handed Claude's reply straight to `json.loads`; an empty reply, or one wrapped in a code fence or a sentence, failed the whole question with a 500. | The parser unwraps a fenced or prose-wrapped object and names an empty reply; the review goes through it, so the service's one retry applies; and the review node degrades to internal evidence on any review failure, logging one WARNING (exception class and shape message, never the reply's text). The question then answers from internal evidence or says honestly that there is not enough (FR-15). | `claude/parser.py`, `orchestration/nodes/review_external.py`, `test_claude_parser.py`, `test_external_fallback_degrades.py` |

Left as is, on purpose:

- `vault-slack.service` loads the whole `.env.server`, so the Slack process can
  read every secret in it. A separate env file would not be a boundary: the
  process runs as the same `vault` user and could read the file anyway. Not
  worth a second secrets file for the maintainer to keep in step.
- External pages carry no fetch timestamp, in Slack or in the browser: the
  API's `sources` payload has none. FR-13 asks for one. That is a graph change,
  not a Slack one.

---

## 2. The short version

1. **The VM's base branch changes.** After merge, running `ops/deploy.sh` with no
   argument deploys `origin/main`. It used to deploy `origin/deploy`. The script
   that runs is the copy checked out in `/srv/vault/repo`, not the one in the
   release, so that checkout's branch decides which deploy logic you get.
2. **The first deploy refuses to start until `.env.server` is updated.** Preflight
   now requires about 37 new settings and `auto-embed` on the host. This fails
   safely: nothing is built and the live release is left alone.
3. **The API changes shape.** It requires browser login. It serves the compiled UI
   itself at `/`. Before every start it applies the database schemas and runs
   an offline check of the sanitizer model. It also loads a local NER model
   (GLiNER on CPU torch) into its own process.
4. **The Slack app's contract changes.** It now needs a service token file. If it
   is restarted without one, it crash-loops every 10 seconds. **Stop `vault-slack`
   before the first deploy** and start it again only after issuing the token.
5. **PostgreSQL is recreated once, on the first deploy** (new `shm_size` and init
   mount), and then left alone by later deploys. **Take a verified backup
   first**, using the corrected temporary script in step 2 of section 5. The
   backup script the VM has today fails on valid archives.

---

## 3. Before and after, at a glance

| Area | VM today (`deploy`) | After PR #31 |
|---|---|---|
| Default deploy ref | `origin/deploy` | `origin/main` |
| Browser access | Anonymous | Login required (`AUTH_ENFORCE=1`), company email domain allowlist, no email or reset link |
| UI delivery | Served by the API from `frontend/dist` | Same, now with a CSP computed from the shell, and a cross-site write guard |
| API start | Starts even if Postgres is down, and reports degraded | `ExecStartPre` runs schema migration, then an offline sanitizer inference. Either failing blocks the start; systemd retries every 5 s without a start-rate limit. |
| Sanitizer | Not installed on the host | `uv sync --extra sanitizer` (CPU torch and `gliner==0.2.29`). Weights for `knowledgator/gliner-pii-base-v1.0` are cached in `/srv/vault/shared/huggingface` |
| Unit files | Installed once by bootstrap | Reinstalled from the selected release on every activate, **including rollback** |
| Slack to API | `POST /api/ask` with `stream:false`, no authentication, any command | `POST /api/integrations/slack/ask` and `GET /api/integrations/slack/status` with a bearer service token; `/api/ask` now returns 401 to it; `/clickup`, `/comments`, `/attachment` refused |
| `/api/health` `generation` | `claude` binary exists | `claude auth status` succeeds (cached 60 s), so an expired Claude login now shows as `degraded` |
| Postgres container | 64 MB `/dev/shm`, init SQL mounted from the release | `shm_size: 512m`, init SQL mounted from `shared/init` (recreated once) |
| Backup verification | Broken `pg_restore --list /dev/stdin` | Fixed. Restore check runs serially at 64 MB maintenance memory. |
| New shared dirs | | `shared/huggingface`, `shared/cache`, `shared/config` (mode 700), `shared/init` (755) |

---

## 4. The `ops/` directory, file by file

### `ops/deploy.sh` (changed)

- `DEFAULT_REF` is now `origin/main`. While the PR is open, always pass the ref:
  `bash /srv/vault/repo/ops/deploy.sh origin/deploy-main-integration`.
- **New preflight checks.** Each one stops the deploy until it passes:
  - `auto-embed` must be on `PATH`, for ClickUp and external-page ingestion.
  - `.env.server` must contain these exact lines: `AUTH_ENFORCE=1`,
    `AUTH_COOKIE_SECURE=1`, `HF_HUB_OFFLINE=1`, `SANITIZER_DETECTOR=encoder`,
    and `HF_HOME=/srv/vault/shared/huggingface`. The match is on the whole line,
    so a trailing space or a CRLF fails it.
  - If `SANITIZER_CLIENT_NAMES_FILE` is set, it must name a readable file. Leave it
    blank to go without the dictionary.
- **The build step grew.** `uv sync --extra sanitizer` pulls CPU torch from
  `download.pytorch.org` and GLiNER from PyPI. `provision_sanitizer` downloads the
  model from `huggingface.co` into the shared cache, then proves it loads with
  the network off. The build therefore needs outbound access to PyPI,
  download.pytorch.org, huggingface.co and the npm registry. At runtime the
  API runs with `HF_HUB_OFFLINE=1`.
- **`activate` copies `chunks.sql` into `shared/init/`** before `compose up`, so
  the Postgres container's configuration is the same from one release to the
  next and it is not recreated per deploy.
- **`activate` reinstalls unit files from the release** it activates, then runs
  `daemon-reload`. That means a rollback also rolls the unit back. The Slack unit
  is replaced only if one is already installed.
- The Slack guard now uses `systemctl cat` instead of `systemctl list-unit-files`.
  `cat` fails clearly when the unit is not installed.
- The health gate is `curl --max-time 15 … | jq '.status == "ok" and .frontend
  != false'`, tried 30 times, 5 seconds apart. A failed gate rolls back
  automatically. The 15 s covers the first uncached `claude auth status`.

### `ops/vault-api.service` (changed)

- `ExecStartPre=… python -m src.db.migrate`: applies the application schemas
  (users, sessions, conversations, proposals, ClickUp chunks, comments,
  attachments, inventory). It is idempotent, and runs on every start and reboot.
- `ExecStartPre=… python -m deployment.sanitizer`: one offline inference. A
  missing or corrupt cache fails the start instead of silently switching
  detectors.
- `Environment=PYTHONPATH=/srv/vault/current/backend/src`,
  `TimeoutStartSec=300` (room for loading torch in the pre-start check), and
  `StartLimitIntervalSec=0` so the reboot retry loop below never trips
  systemd's start-rate limit.
- **Behaviour at boot.** The migration needs Postgres, and `Wants=docker.service`
  does not wait for the container to be healthy. Expect failed start attempts
  in the journal after a reboot, retried every 5 seconds (`Restart=always`),
  until Postgres accepts connections.
- **Unchanged, but now carrying more:** `MemoryMax=2500M`, `MemoryHigh=2200M`. That
  budget now holds the API, the GLiNER model and torch, and every Claude CLI
  child process. An OOM kill restarts the whole cgroup (see section 6).

### `ops/vault-slack.service` (file unchanged, behaviour changed)

The unit file is identical to `deploy`. The code it runs is not:

- `slack_app/config.py` refuses to start without `VAULT_SERVICE_TOKEN_FILE`
  pointing at a readable token of 32 to 256 characters.
- It calls the new scoped routes with `Authorization: Bearer <token>`.
- It reads the token once, at start. Rotating the token needs
  `systemctl restart vault-slack`. The API side needs no restart, because it
  re-reads the digest file on every request.
- The unit loads the whole `/srv/vault/.env.server`. See "Left as is" in
  section 1 for why that stays.

### `ops/bootstrap.sh` (changed)

Creates `shared/huggingface`, `shared/cache` and `shared/config` (mode 700) and
`shared/init` (755). It is idempotent, so on the existing VM run it once,
**as `vault`**. The directories must be owned by the user the services run as.

### `ops/backup.sh` (changed)

- Fixes a false failure: `pg_restore --list` now reads stdin directly.
- The nightly restore check now runs with
  `max_parallel_maintenance_workers=0`, `maintenance_work_mem=64MB` and
  `--exit-on-error`. Only that session is affected.
- Operational note: the check still restores the **whole** database, including
  the HNSW index, into a scratch database on the live server every night. On
  4 cores that is a real CPU and I/O load at 03:00. Watch how long it takes as the
  corpus grows.
- The `vault-backup` and `vault-health` timers are **not** in `ops/`. They are
  heredocs in `docs/vm-mvp-deployment-plan.md` section 13, and bootstrap does not
  install them. `OnCalendar` uses the host's timezone, not the `TZ=Africa/Cairo`
  set in `.env.server`, which reaches only the services.

### `ops/health-monitor.sh` (unchanged)

The script is the same, but its signal improved. `generation` now fails when the
Claude login has expired, which is the failure this monitor was written for.
The check behind it runs at most once a minute.

### `ops/validate_units.py` (new, CI only)

Runs `systemd-analyze verify` on both units, with host paths substituted. It
checks syntax only, not runtime permissions.

### `compose.server.yml` (changed)

`shm_size: "512m"` on Postgres, so parallel HNSW builds do not overflow Docker's
64 MB `/dev/shm`. The init schema is mounted from `/srv/vault/shared/init`
rather than from the release. Both changes recreate the container once, on the
first deploy: expect a few seconds of database downtime while the old API is
still serving.

### `.env.server.example` (changed)

New keys to copy into the live `/srv/vault/.env.server`. **Bootstrap never
overwrites an existing file**, so this is a manual edit.

| Group | Keys | Notes |
|---|---|---|
| Sanitizer | `HF_HOME`, `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, `SANITIZER_DETECTOR=encoder`, `SANITIZER_CLIENT_NAMES_FILE`, `SANITIZER_MAX_CONCURRENT=1`, `XDG_CACHE_HOME`, `NPM_CONFIG_CACHE` | `SANITIZER_MAX_CONCURRENT=1` is lower than main's default of 2, which suits the memory ceiling. Blank client-names file is allowed. |
| Slack credential | `VAULT_SERVICE_TOKEN_FILE`, `VAULT_SLACK_TOKEN_HASH_FILE` | Under `shared/config/`. The API reads the digest, Slack reads the token. |
| Auth | `AUTH_ENFORCE=1`, `AUTH_ALLOWED_EMAIL_DOMAINS`, `AUTH_BOOTSTRAP_ADMIN=1`, `AUTH_COOKIE_SECURE=1`, `AUTH_COOKIE_SAMESITE=lax`, `AUTH_APP_BASE_URL`, `AUTH_CORS_ORIGINS=`, `AUTH_TRUST_FORWARDED_FOR=1`, `AUTH_TRUSTED_PROXY_COUNT=1`, `AUTH_LOCKOUT_THRESHOLD=5`, `AUTH_REQUIRE_HTTPS=0` | `REQUIRE_HTTPS` must stay 0: Tailscale Serve terminates TLS, and the Slack app and health monitor call `http://127.0.0.1:8000` directly. |
| Generation | `PROPOSAL_GENERATION_BACKEND`, `REVIEW_GENERATION_BACKEND`, `LOCAL_GENERATION_BACKEND` (all `claude`), `RETRIEVAL_MIN_SEMANTIC_SCORE=0.52` | |
| ClickUp | `CLICKUP_SYNC_ENABLED=0`, `CLICKUP_TOKEN`, `CLICKUP_TEAM_ID`, `CLICKUP_ALLOWED_LIST_IDS`, `CLICKUP_BLOCKED_LIST_IDS`, `CLICKUP_COMMENTS_ENABLED=1`, `ATTACHMENTS_ENABLED=0` | Off until explicitly enabled. |
| Refresh | `REFRESH_ENABLED=0`, `TZ=Africa/Cairo`, `REFRESH_COLLECTIONS`, `REFRESH_DAYS=4,5`, `REFRESH_START_HOUR=0`, `REFRESH_END_HOUR=24` | Days 4 and 5 are Friday and Saturday. |

---

## 5. Upgrade runbook for the existing VM

Run these steps as `vault` unless the step says `sudo`. Use a staging copy for
the rollback rehearsal, not the live database.

1. **Record where you are.**
   ```bash
   readlink -f /srv/vault/current
   cat /srv/vault/shared/deployed-versions.txt
   docker inspect vault-postgres --format '{{.Created}}'
   ```
2. **Take a verified backup with the corrected temporary script.** The VM's
   current `backup.sh` fails on valid archives. Use the `sed` recipe in
   `docs/vm-integration-testing.md` section 9, then copy the dump off the VM.
3. **Stop Slack:** `sudo systemctl stop vault-slack`. It stays stopped through the
   deploy (`try-restart` leaves a stopped unit alone).
4. **Host prerequisites.** Check each of these:
   - `auto-embed` 1.2.5 is on `/usr/local/bin`.
   - Node 22, `uv`, `jq` and `flock` are installed.
   - `/usr/local/bin/claude` is pinned (2.1.234) and `claude auth status`
     succeeds as `vault`.
5. **Update the repo checkout** that runs the deploy script:
   ```bash
   cd /srv/vault/repo && git fetch origin
   git switch deploy-main-integration   # after merge: git switch main
   git pull --ff-only
   ```
6. **Re-run bootstrap** for the new directories: `bash /srv/vault/repo/ops/bootstrap.sh`.
7. **Edit `/srv/vault/.env.server`.** Add every key in section 4, replace every
   `CHANGE_ME`, and keep it at 0600 with LF line endings. Validate it:
   `docker compose --env-file /srv/vault/.env.server -f /srv/vault/repo/compose.server.yml config --quiet`.
8. **Deploy an explicit ref:**
   `bash /srv/vault/repo/ops/deploy.sh origin/deploy-main-integration`.
   The first build downloads torch and the model, so it is slow.
9. **Verify.** Commands are in section 7.
10. **Create the first account.** Sign up through the tailnet URL with an
    allowed domain. `AUTH_BOOTSTRAP_ADMIN=1` covers the first administrator.
11. **Slack.** Only after the API is healthy:
    - issue the token with `vault_python -m auth.service_token issue …`, as in
      guide section 6
    - install `ops/vault-slack.service`
    - run `sudo systemctl enable --now vault-slack`
    - check `/vault status`, then `/vault /clickup x` (must be refused)
12. **After merge:** switch the repo checkout to `main` and deploy `origin/main`,
    following [deploying-from-main.md](deploying-from-main.md). Every later
    deploy follows the routine on that page.

`vault_python` is the helper defined in `docs/vm-integration-testing.md`
section 4. It runs the release's Python as `vault` with the service's env file.

**Password resets are now an operator job.** The Vault sends no email.
Main's new command `python -m auth.reset_password person@domain` prompts for the
new password twice, clears the lockout and ends every session. It needs a
terminal, so use the helper with `--pty` in place of `--pipe`:

```bash
sudo systemd-run --quiet --wait --pty --collect --uid=vault --gid=vault \
  --working-directory=/srv/vault/current/backend \
  --property=EnvironmentFile=/srv/vault/.env.server \
  --setenv=PYTHONPATH=/srv/vault/current/backend/src \
  /srv/vault/current/backend/.venv/bin/python -m auth.reset_password person@example.com
```

---

## 6. Risks to watch, most important first

1. **API memory ceiling.** `MemoryMax=2500M` now covers the API, the GLiNER model
   with CPU torch, and Claude CLI children. Nobody has measured it on the VM under
   concurrent load. Check it under 3 simultaneous questions:
   `systemctl show vault-api -p MemoryPeak -p NRestarts`. If it approaches the
   ceiling, raise `MemoryMax` rather than letting the cgroup be OOM-killed
   mid-answer. The 12 GB budget as configured is Ollama 5 GB, Postgres 1.5 GB,
   API 2.5 GB and Slack 0.4 GB, which leaves about 2.6 GB for the OS, Docker and
   an interactive Claude session.
2. **Client IP behind Tailscale Serve.** With `AUTH_TRUST_FORWARDED_FOR=1` and
   `AUTH_TRUSTED_PROXY_COUNT=1`, the client is the right-most `X-Forwarded-For`
   entry. Tailscale Serve sets that header; if a future front end does not,
   every browser looks like `127.0.0.1` and the per-IP login limit (30 per 15
   minutes) and signup limit (5 per hour) are shared by the whole company.
   Verify after the first sign-ins that the recorded address is the laptop's
   tailnet IP, not loopback.
3. **Health depends on the Claude login.** If the shared Claude session has
   expired, `/api/health` is `degraded` and every deploy rolls back. Log in
   again before deploying.
4. **Disk.** Each kept release (3) now has its own virtualenv with CPU torch and
   GLiNER. This is not measured. Check `du -sh /srv/vault/releases/*` against the
   60 GB disk after the first deploy.
5. **Rollback does not undo schemas.** Rolling back to a pre-auth release gives an
   anonymous app over an authenticated database. Treat only releases with
   compatible schemas as rollback targets.
6. **Lock file names changed.** The file names for ingestion locks keyed by URL are
   now hashed. A lock held by the old release during the switch would not be seen
   by the new one. The restart in `activate` makes this unlikely, but don't deploy
   in the middle of the weekend refresh window.

Closed by the fixes in section 1: Slack posting ClickUp material (refused);
Postgres recreated on every deploy (init mount moved); the deploy gate timing
out on a healthy service (cached check, longer gate); the start-rate limit at
boot.

---

## 7. Verification checklist after deploy

```bash
curl -fsS http://127.0.0.1:8000/api/health | jq .
#   status "ok"; generation, retriever_loaded, graph_ready, frontend and auth_enforced all true
sudo journalctl -u vault-api -n 80 --no-pager
#   "Schema is up to date" and "Sanitizer loaded and inference completed offline" before uvicorn starts
curl -s -o /dev/null -w '%{http_code} %{content_type}\n' http://127.0.0.1:8000/ask
#   200 text/html
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/api/ask \
  -H 'Content-Type: application/json' -d '{"question":"test"}'
#   401
systemctl show vault-api -p MemoryCurrent -p MemoryPeak -p MemoryMax -p NRestarts
docker stats --no-stream
docker inspect vault-postgres --format '{{.Created}}'   # unchanged by the next deploy
du -sh /srv/vault/releases/* /srv/vault/shared/huggingface
```

Then do the browser, Slack, ClickUp, backup and rollback acceptance in
`docs/vm-integration-testing.md` sections 5 to 9.

---

## 8. What the review verified, and what it did not

### Final run, 2026-09-15, on `2cdbf78`

`main` was still `c62779f` and the branch already contained it, so the tested
tree is the tree that merges. Windows host, throwaway pgvector container,
nothing touching a live database and no model called.

| Area | Result |
|---|---|
| GitHub CI | Backend and frontend jobs passed; the PR reported clean to merge |
| Backend test suite | **1,898 passed, 0 failed, 10 skipped, 309 subtests**, in 5 m 44 s. The 10 skips are the ClickUp comment-sample tests, which need a confidential `samples.jsonl` that is not on the test machine, as in every earlier run. |
| Static checks | Ruff error checks and `compileall` clean |
| Database, in `deploy.sh` order | `chunks.sql` (first start), then the numbered ledger applied exactly as `run_migrations` does it (`0001_baseline.sql` recorded), then `python -m src.db.migrate` twice: all clean, 14 tables, the second run a no-op |
| Frontend | `npm ci` (369 packages), lint with 0 errors and the 6 existing react-refresh warnings, production build |
| Units and scripts on Linux | `systemd-analyze verify` on Debian trixie accepts both units, including `StartLimitIntervalSec=0`; shellcheck reports nothing at warning level or above on the four `ops/*.sh`; `bash -n` passes |
| Compose | Both files validate; the resolved server config mounts `/srv/vault/shared/init` read-only at `/docker-entrypoint-initdb.d` |
| Diff hygiene | No whitespace errors, conflict markers, secret-shaped strings or files over 500 KB; no CRLF in any VM-facing file |

**Live boot.** The real API was started under uvicorn against the same
database and the built UI, with `AUTH_ENFORCE=1`, and exercised over HTTP.
It answered `/api/health` in 7 s with `status`, `generation`,
`retriever_loaded`, `graph_ready`, `frontend` and `auth_enforced` all good.
Checked and behaving as intended:

- The UI shell at `/` and at a client route, with a CSP that pins the inline
  script by hash; hashed assets cached as immutable; a missing asset and an
  unknown `/api` path both 404, never the HTML shell.
- Anonymous `/api/ask` and `/api/conversations` refused with 401; a
  cross-site write refused with 403 before authentication.
- Signup on an allowed domain (the first account gets the admin role), the
  session cookie authenticating `/api/auth/me`, a write without the CSRF
  header refused with 403 and accepted with it, and a signed-in cross-site
  write still refused.
- A browser session cannot call the Slack route; the Slack token opens no
  browser route; Slack status answers with the token and 401 without it;
  `/clickup`, `/comments` and `/attachment` are refused with the
  documentation-only message; `conversation_id` and `stream: true` are
  rejected; revoking the digest takes effect with no restart.
- Logout clears both cookies and revokes the session server-side: replaying
  the old session cookie gets `user: null` from `/api/auth/me` (which answers
  200 with no user by design, never 401) and 401 from `/api/conversations`.

The server log had one ERROR line, from this Windows host lacking the GLiNER
weights. It cannot appear on the VM: `vault-api.service` runs the offline
sanitizer check before start and refuses to start without them.

**Observed on the VM** (2026-09-15, release `a7e2d4c`): the deploy passed its
health gate, `vault-api` ran under systemd from `/srv/vault/current`, which
means the schema step and the offline sanitizer inference in `ExecStartPre`
both succeeded there, and a `/vault` question from Slack authenticated with
the service token and ran through the graph as far as the external review.
That failure is the one fixed in `2cdbf78`.

### Not verified

- Sanitizer provisioning from a clean cache (the VM's cache was already
  populated when `a7e2d4c` deployed).
- Memory under combined load.
- Tailscale Serve headers and the client address they produce.
- A complete Slack answer on `2cdbf78`, and Slack's own display of the
  rendered message (the renderer is tested on its output).
- Live ClickUp.
- Backup and rollback on the real volume.
- That `docker compose up` leaves the Postgres container alone on the second
  deploy. The reasoning (Compose recreates on a config-hash change, and the
  bind source is part of that hash) is sound, but check `{{.Created}}`.

---

## 9. Decisions the devops lead still needs to make

1. Should Slack ever be allowed `/clickup`, `/comments` or `/attachment`? It is
   refused now, as the safe default. Allowing it needs an ADR-004 amendment.
2. What `MemoryMax` should the API have, once measured? (Risk 1.)
3. Who performs password resets, and who owns `AUTH_ALLOWED_EMAIL_DOMAINS` and the
   optional client-name file?
4. When is the `deploy` branch retired, now that `main` is the VM's default ref?
