# Deploying The Vault from `main`

From the merge of PR #31 on, `main` is the only branch the VM is deployed
from. `deploy` and `deploy-main-integration` are retired. This page covers
the one-time switch and the routine for every deploy after it.

Who this is for: whoever runs the VM. Every command runs on the VM as `vault`
unless it says `sudo`.

---

## 1. What changes

| | Before | From now on |
|---|---|---|
| Release source | `origin/deploy`, then `origin/deploy-main-integration` while PR #31 was under review | `origin/main` |
| `ops/deploy.sh` with no argument | deployed `origin/deploy` | deploys `origin/main` (`DEFAULT_REF`) |
| `/srv/vault/repo` checkout | on `deploy` or `deploy-main-integration` | on `main` |

One detail matters more than the rest: **the `deploy.sh` that runs is the copy
checked out in `/srv/vault/repo`**, not the one inside the release it builds.
The script fetches before it builds, but it cannot update itself. If the
checkout sits on an old branch, you run old deploy logic. Keep the checkout
on `main` and update it before every deploy. The CI/CD workflow does this
automatically for its tested commit.

---

## 2. Before switching (once)

1. **Confirm the merge.** PR #31 is merged, and CI passed on the resulting
   `main` commit (the Actions tab on GitHub, or the green check beside the
   commit).
2. **Record where the VM is.**
   ```bash
   readlink -f /srv/vault/current
   cat /srv/vault/shared/deployed-versions.txt
   docker inspect vault-postgres --format '{{.Created}}'
   ```
3. **Check the release is recent enough.** If `current` is `a7e2d4c` or
   `2cdbf78` (a release built from PR #31), `.env.server`, the shared
   directories and the Postgres init mount are already right, and nothing
   needs changing before the switch. If it is anything older, do the full
   upgrade in [pr-31-vm-impact.md](pr-31-vm-impact.md) section 5 first.
4. **Take a backup.**
   ```bash
   bash /srv/vault/current/ops/backup.sh
   ls -lh /srv/vault/shared/backups/ | tail -3
   ```
   The script in releases from PR #31 is the fixed one. It should finish with
   `Created /srv/vault/shared/backups/vault-<time>.dump`.

---

## 3. Switch the checkout and deploy (once)

```bash
cd /srv/vault/repo
git status --short                  # expect no output
git fetch --prune origin
git switch main
git pull --ff-only origin main
git log -1 --oneline                # the commit that merged PR #31
bash ops/deploy.sh                  # no argument: origin/main
```

What to expect:

- **A new release is built**, even though its code matches the release that
  is running: the merge commit has its own sha, and releases are keyed by
  sha. The build runs `uv sync`, checks the sanitizer against the existing
  cache, and builds the UI, which takes a few minutes. The live service is
  untouched while the release builds. Activation restarts services before
  the health gate; if activation or health fails, rollback is attempted.
- **Postgres should not be recreated** this time. PR #31 moved its init
  mount out of the release directory, so the container's configuration no
  longer changes from one release to the next. Checking this closes the
  last open item in [pr-31-vm-impact.md](pr-31-vm-impact.md) section 8:
  ```bash
  docker inspect vault-postgres --format '{{.Created}}'   # same as in section 2
  ```
- `vault-slack` is restarted onto the new release automatically if it is
  running. Its token is unchanged.

If `git switch main` or `git pull --ff-only` refuses, the checkout has local
changes or commits. Look at them with `git status` and `git log origin/main..`
before doing anything else. Never reset a checkout you have not read.

---

## 4. Verify the switch

```bash
git -C /srv/vault/repo rev-parse origin/main          # compare with the next line
readlink -f /srv/vault/current                         # must end in that sha
curl -fsS http://127.0.0.1:8000/api/health | jq -c '{status, generation, graph_ready, frontend, auth_enforced}'
sudo journalctl -u vault-api --since "15 min ago" -p err --no-pager   # expect: -- No entries --
```

Then in Slack:

- `/vault status` replies privately that The Vault is online.
- `/vault what is a workflow?` posts one complete answer with sources.
- `/vault /clickup x` is refused privately ("answers from the documentation
  only").

In the browser, sign in and open a saved conversation.

---

## 5. Every deploy from now on

After the [one-time CI/CD setup](continuous-deployment.md), pushes to `main`
deploy automatically when both frontend and backend CI pass. Pull requests
and pushes to other branches run CI only. The workflow deploys the tested
SHA, skips superseded commits, and serializes production deployments.

For a manual deployment:

```bash
cd /srv/vault/repo && git pull --ff-only origin main
bash ops/deploy.sh
```

Rules that keep this safe:

- **Only deploy a `main` commit whose CI passed.** `deploy.sh` with no
  argument takes the tip of `main`, whatever it is. To deploy a specific
  tested commit, pass it: `bash ops/deploy.sh <sha>`.
- **Automatic deployment needs configuration.** The `production` GitHub
  environment, Tailscale credentials, VM access and repository variable
  `VAULT_DEPLOY_ENABLED=true` must be configured as
  described in [continuous-deployment.md](continuous-deployment.md).
- **New settings come first.** When a PR adds keys to `.env.server.example`,
  add them to `/srv/vault/.env.server` before deploying. Preflight refuses to
  deploy when a `CHANGE_ME` value or a required line is missing, and a
  refused preflight changes nothing.
- **Unit files need no manual step.** Each deploy installs `vault-api.service`
  (and `vault-slack.service`, if it is installed) from the release it
  activates. Run `ops/bootstrap.sh` again only when a release adds a shared
  directory; its PR will say so.
- **Avoid merging or manually deploying during the weekend refresh window**
  (Friday and Saturday, Cairo time) if `REFRESH_ENABLED=1`, so a deploy does
  not interrupt a sweep. Automatic deployment does not defer for this window.

---

## 6. Rolling back

```bash
bash /srv/vault/repo/ops/deploy.sh --rollback     # the release before the current one
bash /srv/vault/repo/ops/deploy.sh <sha>          # or any main commit you choose
```

A rollback switches code and unit files and restarts the services. The updated
driver stops the API before schema changes and reverses the unified-document
table rename when the selected release still uses `clickup_chunks`. This also
applies to automatic rollback after a failed health check. It does not restore
data or undo arbitrary migrations. Use the updated driver and stop separately
launched ingestion/cleanup jobs; see [the document rollout guide](docs-command-rollout.md)
for the older-driver caveat and manual recovery. A database containing both
document table names is refused without starting the old API or deleting data.
Releases from before PR #31 are anonymous apps and are not supported rollback
targets. Other releases still require compatible code and startup migrations.
The script retains the live and previous releases plus recent history
(`KEEP_RELEASES=3`). A retained release avoids a rebuild, but dependency readiness,
migrations, startup, and health checks can still take minutes. A pruned SHA must
be rebuilt first.

---

## 7. Retiring the old branches

After the `main` release has run through a day of normal use:

- **On the VM** nothing references `deploy` once the checkout is on `main`.
  Releases built from the old branches age out as new ones are deployed.
- **On GitHub**, delete `deploy-main-integration` (GitHub offers this on the
  merged PR) and `deploy`. Nothing is lost: every commit on both branches is
  in `main`'s history after the merge. First check that no open PR targets
  `deploy`, and tell the team, so nobody's local checkout keeps pulling a
  branch that has stopped moving.
- Anything that still runs `deploy.sh origin/deploy` (a shell alias, a note,
  a scheduled job) should drop the argument.

---

## 8. When a deploy stops

| Message | Meaning | What to do |
|---|---|---|
| `Replace every CHANGE_ME value` / `VM releases require ...` | `.env.server` is missing a setting the release needs | Add it, then deploy again. Nothing was changed. |
| `Another Vault deployment is already running.` | Another `deploy.sh` holds the lock | Wait for it. The lock is released when that process exits. |
| `Activation failed or was interrupted` | Activation or health failed; recovery was attempted | Inspect the deployment journal for the rollback result. Check Claude login as `vault` if health failed. |
| `Not possible to fast-forward` on `git pull` | The checkout has commits of its own | `git log origin/main..` shows them; decide with the team, never force. |
