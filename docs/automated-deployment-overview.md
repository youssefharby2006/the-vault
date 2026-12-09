# Automated deployment: the short guide

**Goal:** merge into `main`, pass CI, deploy that tested commit to the Vault VM, then verify health. If activation fails, attempt to restore the previous release.

This describes the implemented flow. It becomes automatic after the workflow is merged and the external configuration below is ready.

## 1. The deployment flow

```mermaid
flowchart TD
    A[Open a PR to main] --> B[Run frontend and backend checks]
    B --> C[Review and merge the PR]
    C --> D[Test the resulting main commit]
    D --> E{CI passed and deployment enabled?}
    E -- No --> F[Do not deploy]
    E -- Yes --> G[GitHub runner joins Tailscale and connects by SSH]
    G --> H{VM reachable?}
    H -- No --> I[Defer; a later hourly run retries]
    H -- Yes --> J[VM validates commit and builds a release]
    J --> K[Activate release and restart API]
    K --> L{Health passes?}
    L -- Yes --> M[Report deployment success]
    L -- No --> N[Attempt rollback; report deployment failure]
```

An activation failure also triggers recovery. A build failure happens before activation, so the previous release stays selected. Authentication/configuration errors fail visibly instead of being treated as an offline VM.

## 2. What runs where

| Part | Location | Main responsibility |
|---|---|---|
| GitHub Actions runner | Temporary machine provided by GitHub | Test code, connect to the VM, and monitor deployment |
| Tailscale | Private network connecting runner and VM | Allow the CI identity to reach the VM |
| Vault VM | `100.81.101.92`, Linux user `vault` | Build and run the application |
| `systemd` | On the VM | Manage the API service and the deployment process |
| PostgreSQL and Ollama | Docker containers on the VM | Database and model services |
| API and built frontend | On the VM | Python API serves requests and the built browser UI |

The API runs as `vault-api.service`, listening on `127.0.0.1:8000`. Tailscale Serve provides access to the application. The CI connection uses SSH on port 22. There is no permanent GitHub runner installed on the VM.

## 3. The four files to remember

| File | What it does |
|---|---|
| [`cicd.yml`](../.github/workflows/cicd.yml) | Decides when checks and deployment run. Deployment waits for both CI jobs. |
| [`ci_deploy.py`](../ops/ci_deploy.py) | Runs on GitHub: checks reachability, sends the request through SSH, polls progress, and reports the result. |
| [`ci-deploy-remote.sh`](../ops/ci-deploy-remote.sh) | Runs on the VM: checks prerequisites, verifies the commit, and starts a deployment unit. |
| [`deploy.sh`](../ops/deploy.sh) | Runs on the VM: builds, activates, checks health, and attempts rollback when needed. |

The deployment unit is named `vault-deploy-<sha>.service`. It is separate from `vault-api.service`, so an SSH disconnect does not terminate a deployment already started under systemd.

## 4. What exists on the VM

```text
/srv/vault/
├── repo/                 Git checkout; must be clean and on main
├── releases/<sha>/       Built application for one commit
├── current -> releases/<sha>/
│                         Pointer to the selected release
├── shared/               Logs, caches, ingestion state, and deployment locks
└── .env.server           Application configuration and secrets
```

A **SHA** identifies a Git commit. Keeping releases in separate directories lets the old application keep running while a new one builds. Activation switches `current` and restarts services. A previous complete release provides a rollback target.

The VM needs working GitHub fetch access, Node/npm, Python tooling (`uv`), Docker Compose, application credentials/models, and permission for `vault` to run the deployment's administrative commands without a password prompt. It must already have a working baseline application before the read-only connection check can pass.

## 5. Setup and first deployment, in order

1. **Manager configures Tailscale:** the OAuth client may use `tag:ci-vault`; network policy allows the VM's port 22; Tailscale SSH policy allows login as `vault` without interactive approval.
2. **Manager saves repository secrets:** `TS_OAUTH_CLIENT_ID` and `TS_OAUTH_SECRET`. Remove same-named filler secrets from the `production` environment because they override repository values.
3. **Configure GitHub:** keep the `production` environment restricted to `main`, with no manual deployment approval required. Create repository variable `VAULT_DEPLOY_ENABLED=false`. Tailscale SSH is built in; no SSH mode setting is needed.
4. **Prepare the VM:** clean checkout on `main`, dependencies/configuration ready, API health returning `ok`.
5. **Merge the deployment PR:** require frontend and backend CI to pass. Deployment stays disabled for now.
6. **Run the connection check:** Actions → The Vault CI/CD Pipeline → Run workflow → `main` → `check`. Require the summary **`checked`**. This does not deploy.
7. **Enable and deploy:** set `VAULT_DEPLOY_ENABLED=true`, then run the same workflow on `main` with operation `deploy`.
8. **Verify:** require **`deployed`** or **`already_deployed`**, compare the running release SHA with the workflow commit, and test browser login and a query.

After setup, future merges to `main` trigger testing and deployment automatically. Repository secrets themselves are not restricted to `main`; the deployment job's conditions and environment rules control this workflow's access.

## 6. Important points to remember

- **A PR does not deploy.** Deployment runs from `main` after CI passes and while enabled.
- **Deploy the tested commit.** If main has advanced before the VM checks it, the older request is marked `superseded`.
- **Deployment always uses Tailscale SSH.** `tag:ci-vault` is a Tailscale tag, not a GitHub tag. No deployment private key, known-hosts variable, or `authorized_keys` entry is required.
- **Retries are scheduled hourly at minute 17.** Enabled scheduled runs test main again, then attempt deployment. This frequency was an implementation choice to satisfy the manager's request to retry an offline host later.
- **No merge does not mean no checks.** The hourly GitHub run may connect to the VM and check health even without code changes. It does not rebuild or restart an already-active healthy release. There is no hourly deployment cron job on the VM.
- **Already healthy means no restart.** Repeated checks avoid redeploying a commit already active and healthy.
- **Read the result, not just the green checkmark.** `deferred` means no new deployment started; `checked` means only the access/prerequisite check passed.
- **Recovery has limits.** Rollback restores code and service units, not database contents. It can fail, and power loss cannot run a recovery script. A successful rollback still leaves the deployment marked failed.
- **Active is not necessarily ready.** The API can take several seconds to start listening. Use HTTP health, not only `systemctl status`.
- **Pause with `VAULT_DEPLOY_ENABLED=false`.** This prevents future deployment starts; it does not stop one already running.

Three useful checks on the VM:

```bash
readlink -f /srv/vault/current
curl --max-time 20 -fsS http://127.0.0.1:8000/api/health
sudo journalctl -u vault-api -n 50 --no-pager
```

Use the [setup runbook](continuous-deployment.md) for detailed commands, or the [intern walkthrough](continuous-deployment-intern-guide.md) to study the implementation more deeply.
