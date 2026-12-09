# Deployment

How The Vault reaches production, and how to undo it. For day-to-day
diagnosis see [operations.md](operations.md).

Production is a Proxmox VM (Debian 13, 12 GB RAM, 4 cores, no GPU) reachable
only over the company tailnet. It is not the Mac mini M4 the PRD assumes.

## Layout on the VM

`ops/bootstrap.sh` creates it once, and it is idempotent:

```
/srv/vault/repo/          the git clone, only ever used to produce releases
/srv/vault/releases/<sha> one immutable export per deployed commit
/srv/vault/current        symlink to the live release
/srv/vault/shared/        state that must survive a deploy
/srv/vault/.env.server    secrets, mode 0600, never inside a release
```

`shared/` holds the ingestion working directories (`scraped_pages`,
`chunked_pages`, `embedded_pages`, `ingested`, `locks`), the ClickUp ingest
checkpoint, the backups and the health-monitor state.

Processes:

| Unit | What it runs |
|---|---|
| `ops/vault-api.service` | uvicorn, one worker, as user `vault`, working directory `/srv/vault/current/backend`, with `EnvironmentFile=/srv/vault/.env.server` |
| `ops/vault-slack.service` | The Slack Socket Mode adapter |
| `compose.server.yml` | PostgreSQL and Ollama, both digest-pinned |

The unit sets `PATH` explicitly and deliberately excludes
`/home/vault/.local/bin`, so the service runs the pinned CLI that
`.env.server` names in `CLAUDE_COMMAND` as an absolute path rather than
whatever an interactive session has auto-updated.

Users reach the API through `tailscale serve`, which maps one tailnet URL onto
`127.0.0.1:8000`. The backend serves the built front end from `frontend/dist`
on that same origin, so the browser needs no CORS and every cross-site write is
refused.

## CI

`.github/workflows/cicd.yml` runs on every push and pull request.

Frontend job:

```
npm ci
npm run lint
npm run typecheck
npm run build
```

Backend job, against a real pgvector service container:

```
uv sync --project backend --locked
ruff check --select E4,E7,E9,F backend/src backend/tests
python -m compileall -q backend/src backend/tests
psql "$DATABASE_URL" -f backend/src/db/chunks.sql
python -m src.db.migrate        (run twice, to prove idempotence)
pytest backend/tests -q
docker compose config --quiet
python ops/validate_forge_setup.py
docker compose --env-file .env.server.example -f compose.server.yml config --quiet
bash -n ops/*.sh ops/observability/*.sh
python ops/validate_units.py
python -m unittest discover -s ops/tests
promtool check config, then python ops/validate_dashboard.py
```

Only error-class ruff rules are selected. `npm run lint` reports a few
`react-refresh` warnings and no errors, and no `--max-warnings` is set, so they
do not fail the job.

## Deploy

After both jobs pass on `main`, the deploy job joins the tailnet with a
Tailscale OAuth client and runs `ops/ci_deploy.py`, which connects over
Tailscale SSH and starts `ops/deploy.sh <sha>` on the VM. An hourly schedule
retries when the VM was unreachable, testing `main` again first.

`ops/deploy.sh`:

1. **Preflight** the environment file. It refuses to deploy with
   `AUTH_ENFORCE` off, an insecure cookie, or `SANITIZER_DETECTOR` not set to
   `encoder`.
2. **Build a release directory** beside the running one: export the ref, create
   a fresh virtualenv with `uv sync`, cache the sanitizer weights outside the
   release and prove they load with no network, and build the front end. A
   failure here never touches production.
3. **Apply migrations.** Both the idempotent schema files and the numbered
   `db/migrations/` mechanism, whose applied filenames are recorded in
   PostgreSQL so a rollback never reruns one.
4. **Activate**: validate and start the backing services, switch the `current`
   symlink, install this release unit and restart the service.
5. **Gate on health.** Up to 30 attempts, 5 seconds apart, against
   `http://127.0.0.1:8000/api/health`. A failed activation restores the
   previous release automatically.

Three releases are kept.

```bash
bash /srv/vault/repo/ops/deploy.sh              # deploy origin/main
bash /srv/vault/repo/ops/deploy.sh <git-ref>    # deploy a specific ref
bash /srv/vault/repo/ops/deploy.sh --rollback   # go back one release
```

**Only code rolls back, never the database.** A migration that has been applied
stays applied, so a schema change has to be backward compatible with the
release before it.

Set the repository variable `VAULT_DEPLOY_ENABLED=false` to pause automatic
deployment. `workflow_dispatch` with `operation: check` validates connectivity
without changing anything.

## Backups

`ops/backup.sh`, run by `vault-backup.timer`, writes a custom-format `pg_dump`
into `/srv/vault/shared/backups/`, then verifies it with `pg_restore --list`
and a test restore, because a truncated dump is worse than no dump: it looks
like a backup. Backups are retained 14 days.

**There is no off-machine copy.** If the VM is lost, the backups are lost with
it. Arranging an off-machine destination is the first operational gap worth
closing.

## Health monitoring

`ops/health-monitor.sh`, run by `vault-health.timer` every five minutes, reads
`/api/health`, stores the status in `shared/health-state`, and posts to
`VAULT_ALERT_WEBHOOK` only on a transition. It exists for one failure in
particular: an expired Claude Code login, where retrieval keeps working, the
process stays up, systemd stays green, and every question fails.

The backup and health timer units are described in
`docs/vm-mvp-deployment-plan.md` but are not committed as unit files.

## Metrics

The optional stack in `ops/observability/` is Prometheus, Grafana and Node
Exporter, started with `compose.observability.yml`. The API exposes metrics on
a loopback socket (`METRICS_HOST`, `METRICS_PORT`) rather than on a route. See
[features/observability.md](features/observability.md) and
[ops/observability/README.md](../ops/observability/README.md).

## Related documents

| Document | What it covers |
|---|---|
| [docs/vm-operations-guide.md](../docs/vm-operations-guide.md) | Every service on the VM: start, stop, check, update |
| [docs/continuous-deployment.md](../docs/continuous-deployment.md) | The CI/CD design |
| [docs/deploying-from-main.md](../docs/deploying-from-main.md) | Deploying from `main` after the deploy branches were retired |
| [docs/vm-mvp-deployment-plan.md](../docs/vm-mvp-deployment-plan.md) | The original deployment plan, including the timer units |
| [docs/slack-vm-deployment.md](../docs/slack-vm-deployment.md) | The Slack adapter on the VM |
| [DOCKER.md](../DOCKER.md) | All-container development |
