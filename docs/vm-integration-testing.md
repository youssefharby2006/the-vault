# VM acceptance guide: the combined Vault application

Branch: `deploy-main-integration`, created from `deploy` after PR #28 and merged with `main`.

This guide tests the combined deployment: browser accounts, saved conversations,
proposal builder and reviewer, ClickUp ingestion and attachments, Slack Socket
Mode, and scheduled refresh. Run it on the Debian VM using the `vault` account.
Record the tested commit and each result; local/CI tests do not replace these VM
checks. Use synthetic documents and a designated ClickUp test list for acceptance.

## 1. Prepare the VM and select the candidate

The host needs Docker with Compose, Git, Python 3.13, uv, Node 22/npm, jq,
util-linux (`flock`), curl, and Tailscale. Install the pinned CLIs from the
[deployment plan](vm-mvp-deployment-plan.md): `auto-embed` 1.2.5 and Claude Code
2.1.234. Log into Claude as `vault` and keep `CLAUDE_COMMAND` pointed at the
pinned system-wide executable. The application runs under systemd; Compose runs
PostgreSQL/pgvector and Ollama.

For an existing VM, take a database backup before changing its release. Use a
staging VM or a separate database copy to test a fresh installation and rollback.
Do not delete a working database volume to simulate an empty installation.

```bash
cd /srv/vault/repo
git fetch origin
git switch deploy-main-integration
git pull --ff-only origin deploy-main-integration
git rev-parse HEAD
node --version
uv --version
/usr/local/bin/claude auth status
auto-embed --help
bash ops/bootstrap.sh
```

On a new VM, first create `/srv/vault` owned by `vault` and clone this repository
into `/srv/vault/repo`. Bootstrap creates persistent state directories and installs
and enables the API unit. It creates `.env.server` only when absent; an existing
VM must add the new settings manually. Run it again on an existing VM: this
release adds `shared/huggingface`, `shared/cache`, `shared/config` and
`shared/init` (where deploy.sh places the Postgres first-start schema).

The first deployment of this release recreates the PostgreSQL container once,
for its new `shm_size` and init mount. Expect a few seconds of database
downtime during `compose up`; the old release keeps serving until the health
gate passes. Later deployments leave the container alone: the init schema is
copied into `shared/init` rather than mounted from the release directory, so
the container's configuration no longer changes from release to release.
Confirm with `docker inspect vault-postgres --format '{{.Created}}'` before
and after the second deployment.

## 2. Configure the combined application

Edit `/srv/vault/.env.server` using `.env.server.example` from this branch. Replace
every `CHANGE_ME`, use the same PostgreSQL password in both password fields, and
keep permissions at `0600`. Do not paste the filled file into tickets or commits.

| Configuration | Required setting or check |
|---|---|
| Browser access | `AUTH_ENFORCE=1`, `AUTH_COOKIE_SECURE=1`, allowed company email domains, and the actual HTTPS tailnet URL in `AUTH_APP_BASE_URL`. |
| Proxy | `AUTH_TRUST_FORWARDED_FOR=1` for the controlled Tailscale proxy; API and database bindings remain loopback-only. |
| CORS | Leave both `AUTH_CORS_ORIGINS` and `CORS_ALLOWED_ORIGINS` empty for the same-origin UI. Explicitly name an origin only if a separate UI needs credentialed access. |
| Sanitizer | `SANITIZER_DETECTOR=encoder`, `HF_HOME=/srv/vault/shared/huggingface`, `HF_HUB_OFFLINE=1`; the client-name dictionary is optional. |
| Generation | `GENERATION_BACKEND`, `LOCAL_GENERATION_BACKEND`, `PROPOSAL_GENERATION_BACKEND`, and `REVIEW_GENERATION_BACKEND` are `claude`; use the pinned CLI/login. |
| Time | `TZ=Africa/Cairo`; refresh window is Friday/Saturday, hours 0 through 24. |
| Optional integrations | Start with `CLICKUP_SYNC_ENABLED=0`, `ATTACHMENTS_ENABLED=0`, `REFRESH_ENABLED=0`, and no enabled Slack service. Enable them explicitly in the later sections. |

The manual client-name dictionary is optional. To skip the text file, set this
value in `/srv/vault/.env.server`:

```dotenv
SANITIZER_CLIENT_NAMES_FILE=
```

Automatic sanitization and model readiness checks still run. Without a manual
dictionary, some client names (especially ordinary words or product names) may
be missed before material is sent to Claude. Main's existing warning remains.

If you choose to use the dictionary, keep the example path and create
`/srv/vault/shared/config/client_names.txt`, owned by `vault`, mode `0600`,
with one name per line. A nonempty configured path must point to a readable
file; leave the environment setting blank rather than pointing at a missing
file. The format is in `backend/src/client_names.example.txt`.

```bash
chmod 600 /srv/vault/.env.server
docker compose --env-file /srv/vault/.env.server -f compose.server.yml config --quiet
```

For an existing Slack installation, stop it before the first integration deployment:

```bash
sudo systemctl stop vault-slack
```

After deployment, issue the service credential and start Slack using section 6.
The stopped service stays stopped during deployment. The browser application
requires login, and Slack uses its own service credential.

## 3. Deploy this branch and verify startup

`ops/deploy.sh` defaults to `origin/main`. Always select the integration branch
explicitly while this PR is under review:

```bash
bash /srv/vault/repo/ops/deploy.sh origin/deploy-main-integration
readlink -f /srv/vault/current
cat /srv/vault/shared/deployed-versions.txt
systemctl is-active vault-api
sudo journalctl -u vault-api -n 80 --no-pager
curl -fsS http://127.0.0.1:8000/api/health | jq .
```

Expected: the release matches the selected commit, API status is `ok`,
`frontend` and `auth_enforced` are `true`, and generation/retriever/graph readiness
are true. The service journal must show successful schema setup and offline
sanitizer inference before Uvicorn begins serving.

Each release installs the sanitizer extra and provisions model dependencies in
the shared cache before activation. It then verifies an inference with network
model downloads disabled. Every API start applies the idempotent application
schemas and repeats offline sanitizer verification. A missing/corrupt model must
fail startup rather than silently change detectors.

The deployment also updates installed service units from the selected release;
this matters when upgrading a VM that still has an older unit without startup
checks. Shared state and secrets survive the release switch.

Expose the one loopback endpoint through Tailscale Serve as described in the
existing deployment plan, then open the configured HTTPS URL from a tailnet laptop.

```bash
tailscale serve --bg 8000
tailscale serve status
curl -fsS -o /dev/null -w '%{http_code} %{content_type}\n' http://127.0.0.1:8000/ask
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/api/ask \
  -H 'Content-Type: application/json' -d '{"question":"test"}'
```

Expected: `/ask` returns HTML (200); the anonymous question returns 401. Loading
an HTML route does not grant access to its protected API data.

## 4. Database and restart checks

Define this helper in the VM shell to run maintenance with the same environment
file as the service, without copying its secrets into shell arguments:

```bash
vault_python() {
  sudo systemd-run --quiet --wait --pipe --collect --uid=vault --gid=vault \
    --working-directory=/srv/vault/current/backend \
    --property=EnvironmentFile=/srv/vault/.env.server \
    --setenv=PYTHONPATH=/srv/vault/current/backend/src \
    /srv/vault/current/backend/.venv/bin/python "$@"
}

vault_python -m src.db.migrate
vault_python -m src.db.migrate
vault_python -m deployment.sanitizer
```

Both schema runs must succeed. Verify tables for users, sessions, conversations,
attachment references, ClickUp chunks/comments, and ingestion inventory exist.
The numbered baseline is only a ledger entry; it does not replace these schemas.
Repeat this check on an existing database restored into staging, not only a new
volume. Save a conversation and proposal, restart `vault-api`, and confirm they
remain available after signing back in.

```bash
sudo systemctl restart vault-api
systemctl is-active vault-api
systemctl show vault-api -p MemoryCurrent -p MemoryPeak -p MemoryMax -p NRestarts
```

During concurrent acceptance tests, observe `docker stats --no-stream` and the
API unit's memory/restart counters. The VM shares its memory between embeddings,
PostgreSQL, sanitizer inference and Claude subprocesses; green readiness alone
does not establish capacity under simultaneous work.

## 5. Browser feature acceptance

Use two test accounts on an allowed email domain. The first account is the
bootstrap administrator on a new database; later accounts are employees.

| Test | Expected result |
|---|---|
| Sign up, sign out, sign back in | Only allowed domains can register; browser cookies work over HTTPS; sign-out revokes the session. |
| Anonymous API request | A question, upload, or proposal request without a session is refused before model work. |
| Ask a known corpus question | A grounded answer streams with source citations; repeated Enter/clicks during one send produce one request. |
| Follow-up and reload | The saved conversation remains; follow-up context uses the correct thread. |
| Account isolation | The second account cannot list/open the first account's conversations or saved proposals. |
| Proposal builder | Open `/build-proposal`, provide a synthetic brief, complete discovery, create the plan, generate sections, edit, and export a DOCX. Reload the saved proposal and verify it survives. |
| Proposal reviewer | Use Review mode with a synthetic supported document; results stream and remain usable. |
| Navigation | Reload `/ask`, `/build-proposal`, a saved conversation and a saved proposal URL directly; client routes receive the app shell. |
| Static/API routing | Missing assets and unknown `/api/*` routes return 404; the API never returns the app shell for an unknown API path. |
| Browser protection | Check CSP and security headers. A cross-site write is refused; normal authenticated same-origin writes pass CSRF checks. |

For cross-site rejection (expect 403 and no generation):

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/api/ask \
  -H 'Origin: https://untrusted.example' -H 'Sec-Fetch-Site: cross-site' \
  -H 'Content-Type: text/plain' -d '{"question":"test"}'
```

## 6. Enable and test Slack

Create/install the Slack app using `backend/src/slack_app/manifest.yaml`. Configure
`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and the command name in `.env.server`.
The two additional file settings are:

```dotenv
VAULT_SERVICE_TOKEN_FILE=/srv/vault/shared/config/slack-api.token
VAULT_SLACK_TOKEN_HASH_FILE=/srv/vault/shared/config/slack-api.sha256
```

Issue the service credential after the first API deployment. The command writes
private files and does not print the raw token. The API checks the digest file
on each request; the Slack process reads the token at startup.

```bash
vault_python -m auth.service_token issue \
  --token-file /srv/vault/shared/config/slack-api.token \
  --digest-file /srv/vault/shared/config/slack-api.sha256
sudo install -m 0644 /srv/vault/current/ops/vault-slack.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vault-slack
systemctl is-active vault-slack
sudo journalctl -u vault-slack -n 40 --no-pager
```

In Slack, run `/vault status`, then `/vault <a known corpus question>`.
Expected: status is private to the asker; the question receives an immediate
acknowledgement followed by **one complete answer**, with sources, in the channel.
There are no streamed answer fragments. External indexing may finish later.

Then run `/vault /clickup what is open?` and `/vault /attachment the brief`.
Expected: an ephemeral reply saying Slack answers from the documentation
only, nothing posted in the channel, no `vault.slack` failure line and no
operator alert. The API refuses these before retrieval (ADR-004: nothing from
ClickUp leaves the machine). The same questions must still work in the browser.

Ask one question the corpus cannot answer but the public web can. Expected:
the message opens with an "Externally sourced" line, each external source is
marked `(external: public web page)`, and the notification preview starts
with `[External]`. Ask one with a code sample in the answer (a HubL or API
question). Expected: the code block arrives verbatim, with `#` and `-` lines
inside it unchanged.

The credential is scoped to `/api/integrations/slack/ask` and `/status`. It cannot
open a browser session, read saved conversations, select a conversation ID, or
call proposal endpoints. Slack questions have no shared browser conversation
history. Keep `AUTH_ENFORCE=1` throughout this test.

Test immediate revocation:

```bash
vault_python -m auth.service_token revoke \
  --digest-file /srv/vault/shared/config/slack-api.sha256
```

`/vault status` must now report unavailable, and questions must fail without
running generation. Issue a replacement using the earlier command and restart
`vault-slack`; status and questions must work again. The API needs no restart
for rotation or revocation. Optionally configure `VAULT_ALERT_WEBHOOK` and verify
that a failed request sends a plain-language incident notification.

## 7. Enable and test ClickUp and attachments

Set a read-only ClickUp credential and workspace ID, and restrict
`CLICKUP_ALLOWED_LIST_IDS` to a designated test list. Then set:

```dotenv
CLICKUP_SYNC_ENABLED=1
ATTACHMENTS_ENABLED=1
```

Restart `vault-api`. Inspect health and the journal for the connector, its
retrievers, and the attachment reader. Use fixtures that contain no real client
secrets, and follow `backend/src/clickup/README.md` for command forms.

1. Create/finish a test task with descriptive text and a comment. Allow one poll
   or run `vault_python -m src.clickup` explicitly; verify it appears in the
   ClickUp collections/inventory.
2. Run `/work` or `/clickup` questions and `/comments` questions in the browser.
   Confirm citations identify the correct task and source.
3. Add a supported attachment/reference, poll again, and use `/attachment` with
   the reference/task. Verify the correct document is read and cited.
4. Edit the task/comment and poll again. The answer must reflect the change;
   an unchanged poll must not create duplicate chunks.
5. Test removal/cleanup only in the designated list. Verify stale material stops
   appearing according to the connector's configured cleanup rules.
6. Test the same commands through `/vault` in Slack. Responses remain one complete
   message and still pass through main's sanitization and source-routing logic.

If using an Ollama generation/attachment-reader mode instead of the configured
Claude paths, provision the required model and adjust the memory allocation
before enabling it. The default server Compose setup pulls only embeddings.

## 8. Enable and observe weekend refresh

Set `REFRESH_ENABLED=1` and restart the API. Keep `TZ=Africa/Cairo` and the stated
Friday/Saturday window. Verify configuration and the last sweep with:

```bash
vault_python -m src.refresh --status
vault_python -m src.refresh --report
```

On staging, a small explicit run can exercise the pipeline without waiting:

```bash
vault_python -m src.refresh --collection hubspot_docs --max-checks 2 --max-reindex 1
```

This explicit maintenance command can fetch/reindex; use staging data. Confirm the
scheduled worker remains within its configured window and its cursor survives a
restart. Check the ClickUp cleanup and authentication cleanup behavior in the
same window. Do not run a manual ClickUp poll concurrently with a scheduled poll
when assessing counts.

## 9. Backups, release failure and rollback

```bash
bash /srv/vault/current/ops/backup.sh
ls -lh /srv/vault/shared/backups/
```

If the currently deployed older script reports `pg_restore could not read ...`,
it may contain `pg_restore --list /dev/stdin`. That command fails on a valid
archive through Docker stdin. This branch omits the filename, which tells
`pg_restore` to read standard input directly, and retains diagnostic stderr.
To take the required backup before upgrading an older release, run a corrected
temporary copy without editing the immutable release:

```bash
umask 077
vault_backup_script=$(mktemp /tmp/vault-backup.XXXXXX.sh)
sed \
  -e 's|pg_restore --list /dev/stdin|pg_restore --list|' \
  -e 's|>/dev/null 2>&1; then|>/dev/null; then|' \
  -e "s|exec -T postgres pg_restore|exec -T -e 'PGOPTIONS=-c max_parallel_maintenance_workers=0 -c maintenance_work_mem=64MB' postgres pg_restore --exit-on-error|" \
  /srv/vault/current/ops/backup.sh > "$vault_backup_script"
bash -n "$vault_backup_script" && bash "$vault_backup_script"
```

Restore verification now builds indexes serially with a 64 MB maintenance limit
for that connection only. This avoids parallel HNSW shared-memory failures on
older PostgreSQL containers without changing the running server's configuration.
The new server Compose file also sets PostgreSQL `shm_size: 512m`, above its
256 MB maintenance setting, for parallel index builds during normal operation.
That container setting takes effect when deployment recreates PostgreSQL, so
complete the backup first. The temporary copy above includes both backup fixes.

The script must finish its restore check before reporting success. Also rehearse
restoring a dump into a separate staging database and inspect saved conversations,
proposals, attachment references and corpus rows; the built-in check only queries
the corpus table. Install the documented health/backup timers if not already
present; bootstrap does not install those timers automatically.

Deploy a second known-good commit and verify saved data survives. On staging,
simulate a pre-activation build/provisioning failure and confirm the live release
symlink remains unchanged. Rehearse rollback:

```bash
bash /srv/vault/repo/ops/deploy.sh --rollback
readlink -f /srv/vault/current
curl -fsS http://127.0.0.1:8000/api/health | jq .
```

Rollback switches code, matching installed unit files, and restarts services.
It does not undo SQL migrations or restore old data. Use a rollback candidate
with compatible application schemas and feature configuration, then retest login,
proposal access, Slack and ClickUp. Do not treat rolling back to an old anonymous
application as acceptable for the combined authenticated deployment.

## 10. Record acceptance and release main

Record the commit, VM resources, enabled integrations, schema/startup results,
all browser/Slack/ClickUp checks, backup/restore outcome, and rollback outcome.
Mark any unavailable integration as untested; do not infer success from `/health`.

After review and merge, move the VM onto `main`. Switch the checkout first,
because the `deploy.sh` that runs is the one checked out in `/srv/vault/repo`:

```bash
cd /srv/vault/repo && git fetch --prune origin
git switch main && git pull --ff-only origin main
bash ops/deploy.sh
```

Merging a PR alone does not deploy the VM. Repeat the smoke checks against the
exact main release and retain the previous compatible release for rollback.
[Deploying from main](deploying-from-main.md) is the full procedure: the
one-time switch, the routine for every later deploy, rollback, and retiring
the `deploy` branches.

## Automated verification recorded for this branch

**Final run, 2026-09-15, on `2cdbf78`** (after merging `main` at `c62779f` and
the review fixes): **1,898 backend tests passed, 0 failed, 10 skipped, 309
subtests**, against isolated PostgreSQL/pgvector with the schemas applied in
`deploy.sh` order; systemd unit verification and shellcheck on Debian; a live
boot of the API checking login, CSRF, the cross-site guard, UI serving and the
Slack credential over HTTP. Details in [pr-31-vm-impact.md](pr-31-vm-impact.md),
section 8.

The first integration run passed **1,848 backend tests and 309 subtests**, including
real ingestion against isolated PostgreSQL/pgvector and local Ollama embeddings.
The **ten confidential ClickUp sample-dependent tests are untested**, as approved
by the requester: the supplied Markdown ZIP does not contain their required
`ingestion-samples/samples.jsonl` records. No tests were removed for this exception.

Frontend lint, type checking and production build; backend static checks; both
Compose configurations; Bash syntax and Linux systemd unit syntax passed. CI
uses its own test database; embedding-dependent tests skip there when Ollama or
`auto-embed` is unavailable, although those tests passed in the local full run.

This evidence does not certify the deployed VM. Model provisioning/inference
under systemd, live Slack/ClickUp credentials, browser acceptance through
Tailscale, workload memory capacity and backup/rollback still require the
acceptance steps above. Provisioning regression tests use model test doubles.
