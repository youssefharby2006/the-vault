# Continuous deployment to the Vault VM

For a short introduction, read the
[automated deployment overview](automated-deployment-overview.md).

Merge into `main` → frontend/backend CI pass → join Tailscale as `tag:ci-vault`
→ deploy the tested SHA to `vault@100.81.101.92` → check health → attempt rollback
on activation failure. See the [workflow](../.github/workflows/cicd.yml),
[runner](../ops/ci_deploy.py), [remote dispatcher](../ops/ci-deploy-remote.sh),
and [release script](../ops/deploy.sh).

Deployment starts disabled. PRs and feature branches only run CI. The `check`
operation checks access without updating the VM or restarting services.

## 1. GitHub configuration

Create **Settings → Environments → production**, allowing only `main`.
For unattended deployment, leave required reviewers and wait timers disabled.
Ensure `main` is the default branch and protect it with frontend/backend checks.

Under **Settings → Secrets and variables → Actions**, configure:

| Name | Type | Value |
|---|---|---|
| `TS_OAUTH_CLIENT_ID` | Secret | Manager's Vault-specific OAuth client ID |
| `TS_OAUTH_SECRET` | Secret | Manager saves the OAuth secret directly in GitHub |
| `VAULT_DEPLOY_ENABLED` | Repository variable | `false` initially; `true` after the connection check |

Secrets may instead be scoped to `production`. Keep
`VAULT_DEPLOY_ENABLED` a **repository variable**: job selection reads it before
entering the environment. Remove empty environment secrets that shadow valid
repository secrets. A secret name existing is not proof that its value works.
Never retrieve or send private credentials through chat.

## 2. Manager's Tailscale configuration

The OAuth client must be allowed to mint auth keys for `tag:ci-vault`. Allow
that tag to reach **only `100.81.101.92:22`**. The workflow uses
`tailscale/github-action@v3` as requested.

**Tailscale SSH is the only supported deployment connection.** It matches the VM configuration.
The manager also needs an SSH policy with `action: accept`, source
`tag:ci-vault`, the VM's existing `tag:intern-vault`, and Linux user `vault`.
Preserve that VM tag: existing gateway grants also depend on it.
The destination tag must identify this VM, not other servers. Network access
to TCP 22 alone is insufficient. Interactive approval rules are unsuitable
for unattended CI. No deployment public key needs installing in `authorized_keys`.
See [Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh).

The deployment workflow no longer reads `VAULT_SSH_MODE`, `VAULT_DEPLOY_KEY`,
or `VAULT_SSH_KNOWN_HOSTS`. Remove these obsolete GitHub entries if no other
workflow uses them; no secret values need retrieving. A separate public-key
helper, if present on main, is unnecessary for this deployment mechanism.

The VM's credential for fetching GitHub is separate from the runner's Tailscale
authentication. Preserve the VM's existing GitHub access.

## 3. VM setup

For a new VM, complete the [deployment plan](vm-mvp-deployment-plan.md) and
`ops/bootstrap.sh`. On the existing VM, verify the following instead of
replacing its working `.env.server`:

- `/srv/vault/repo`: clean checkout of `main`, no extra local commits, GitHub
  remote readable by `vault` without prompts.
- Login shell: Node 22/npm, `uv`, `auto-embed`, Docker/Compose, Git, Bash,
  `curl`, `jq`, `flock`, `timeout`, `systemctl`, `systemd-run`.
- `vault` owns release/shared directories and can use Docker.
- `/srv/vault/.env.server` has real application settings, matching database
  passwords, pinned images and Claude path, auth settings and sanitizer cache
  settings required by `ops/deploy.sh`. Claude login and model cache work as `vault`.
- `vault-api` is enabled; the existing release is healthy.
- Noninteractive sudo permits unit installation, daemon reload, API/optional
  Slack restarts, journal reads, and creation of transient deployment units as
  user/group `vault`. Have the VM admin review the exact `systemd-run` command
  in `ops/ci-deploy-remote.sh`. A restart-only sudo rule is insufficient.

Run these checks as `vault` (no application secrets are printed):

```bash
cd /srv/vault/repo
git status --short
git branch --show-current
git log --oneline origin/main..HEAD
GIT_TERMINAL_PROMPT=0 git ls-remote --exit-code origin refs/heads/main
bash -lc 'command -v uv npm auto-embed docker jq flock systemd-run'
docker compose version
sudo -n -l
systemctl is-enabled vault-api
readlink -f /srv/vault/current
curl -fsS http://127.0.0.1:8000/api/health
```

If still on `observation-system`, preserve and resolve local changes first,
then follow [switching to main](deploying-from-main.md). Once clean:

```bash
cd /srv/vault/repo
git fetch --prune origin
git switch main
git merge --ff-only origin/main
```

Stop if Git refuses; do not force-reset or blindly clean untracked files.
CI refuses dirty/diverged checkouts. A legacy `shared/deploy-ref` file does not
control this mechanism: CI passes the tested SHA explicitly. Check separate
VM timers/scripts for old branch references.

## 4. Enable and test

1. Review and merge this branch through a PR with `VAULT_DEPLOY_ENABLED=false`.
   **Deploy production being skipped on a PR is intentional.**
2. Open [Actions → The Vault CI/CD Pipeline](https://github.com/OmarElgaafary/The-Vault/actions/workflows/cicd.yml).
   Choose **Run workflow → main → operation: check**. CI runs, then the runner
   checks its configuration and VM access. Require summary **checked**; a green
   **deferred** result means the VM could not be reached. Nothing is deployed.
3. Set repository variable `VAULT_DEPLOY_ENABLED=true`. Choose **Run workflow
   → main → operation: deploy**. It tests main again and deploys that SHA if
   main has not advanced. Future merges trigger this automatically. Enabling
   the variable also permits the next hourly run to deploy, so finish VM setup
   before enabling it; do not rely on the manual run being the first attempt.
4. Require summary **deployed** or **already_deployed**, then verify:

   ```bash
   readlink -f /srv/vault/current
   cat /srv/vault/shared/deployed-versions.txt
   curl -fsS http://127.0.0.1:8000/api/health
   sudo journalctl -u 'vault-deploy-<FULL_SHA>.service' --no-pager
   ```

   The release path must end in the tested full GitHub SHA. Test browser login
   and a real query too: the HTTP gate checks `status: ok` and no explicit
   `frontend: false`, not every external integration.
5. Test offline deferral when the GPU node is naturally off, or on staging.
   Expect **deferred**, then a later hourly run to deploy when it returns.
6. Test intentional activation/health failures only on a disposable VM with
   a previous healthy release and backed-up data. Expect a failed CI deployment,
   a rollback journal message, the previous release active, and healthy HTTP.
   Do not break production to test rollback.

The manual button requires the workflow on the default branch. Scheduled runs
can be delayed by GitHub; see [workflow events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows).

Local regression tests do not contact the VM:

```bash
python -m unittest discover -s ops/tests -v
for script in ops/*.sh; do bash -n "$script"; done
python ops/validate_units.py
```

## 5. Retry and recovery

Enabled hourly runs (minute 17) re-run CI on main before deployment. Disabled
schedules skip CI. Pre-request TCP unavailability and busy deployment locks
produce **deferred**, not deployment success. A TCP-denying policy can resemble
an offline host; persistent deferral while the VM is on needs manager inspection.
Authentication errors, missing tools, dirty checkouts and lost SSH connections
after a request fail visibly. Newer main commits supersede older queued commits.

If `VAULT_RESULT=deployed` is followed by an SSH exit-code failure, the dispatcher
observed a successful unit, matching release, and healthy application, but the
session did not finish cleanly. Inspect the VM unit and the `vault` user's login
shell cleanup (`~/.bash_logout`), including any terminal-only `clear_console`
command. Optional console cleanup must not fail a noninteractive session. The
runner deliberately does not ignore nonzero SSH exits after a success marker.

Even without a new merge, an enabled hourly run can connect to the VM and check
its release and health. An already-active healthy release is not rebuilt or
restarted. This schedule runs in GitHub Actions, not a VM cron job.

Deployment runs in a systemd unit independent of the SSH session. A canceled
runner does not stop it. Inspect its journal before retrying. Its start timeout
is 60 minutes, with up to 45 minutes for recovery; GitHub polls for up to 110
minutes. Locks serialize manual and automated releases. No VM cron job or
self-hosted GitHub runner is required.

Failed units are retained to prevent repeatedly deploying the same broken SHA.
Prefer merging a fix. To retry the same SHA, diagnose the failure, confirm its
unit is no longer running, then reset **that specific failed unit**:
`sudo systemctl reset-failed vault-deploy-<FULL_SHA>.service`, and rerun main.
Successful units remain available until stopped or the VM reboots.

Set `VAULT_DEPLOY_ENABLED=false` to pause future deployments and retries.
This does not stop jobs already started. Before manual rollback, pause automation
and verify no deployment is running:

```bash
systemctl list-units --all 'vault-deploy-*.service'
bash /srv/vault/repo/ops/deploy.sh --rollback
```

Rollback restores code/service units, not database contents; migrations must
remain compatible with the previous release. First deployment has no previous
release. Activation failures and SIGTERM attempt recovery, but power loss or
SIGKILL cannot run a shell trap. After reboot inspect health and use the saved
`shared/previous-release` for manual recovery if needed. This mechanism does
not provide zero downtime or coordinate with active refresh sweeps.
