# Testing PR #43 on the VM and ingesting the whole gateway

For whoever runs the VM. Written 2026-09-22 against `main` at `8a12f92` (the
deployed release) and branch `gateway-connector`. Every command runs on the
VM as `vault` unless it says otherwise. Copy them in order.

The plan: leave the deployed `main` release and the API exactly as they are,
check the PR branch out **beside** them, and run the branch's ingest from
that checkout using the release's own Python. This works because the branch
changes no dependency and no database schema (checked:
`git diff origin/main...origin/gateway-connector -- backend/pyproject.toml
backend/uv.lock backend/src/db` is empty). Nothing is deployed unless you do section 9,
which is optional.

Time: about 10 minutes of setup, a 5 minute smoke test, then **about 17
hours** of unattended ingest (measured on this VM on 2026-09-22: embedding
runs on the CPU at about 12 seconds per chunk). Start it in the evening.

---

## 1. Connect and record where the VM is

From your own machine, on the tailnet:

```bash
ssh vault@100.81.101.92
```

Then, on the VM:

```bash
readlink -f /srv/vault/current                 # expect .../releases/8a12f92...
git -C /srv/vault/repo status --short          # expect no output
git -C /srv/vault/repo log -1 --oneline        # expect main
systemctl is-active vault-api.service          # expect active
curl -s localhost:8000/api/health | python3 -m json.tool | grep -E '"status"|clickup_sync'
```

Expect `"status": "ok"` and `"clickup_sync": "disabled"`. Write down the
release sha; section 10 returns to it if anything goes wrong.

## 2. Back up the database

```bash
bash /srv/vault/current/ops/backup.sh
ls -lh /srv/vault/shared/backups/ | tail -3
```

It should end with `Created /srv/vault/shared/backups/vault-<time>.dump`. Do
not continue without it: the full ingest writes a few thousand rows.

## 3. Keep the API's own poller off, and make that unambiguous

The deployed `main` code does not know the branch's rules. If its poller ran
during the test, it would prune what the branch indexes on purpose (open
Templates tasks, for one). So it stays off until the PR is merged and
deployed.

`/srv/vault/.env.server` sets `CLICKUP_SYNC_ENABLED` twice today, `=1` then
`=0`. systemd takes the last, so it is off, but the file reads as if it were
on. Remove the first line:

```bash
grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server
sed -i '/^CLICKUP_SYNC_ENABLED=1$/d' /srv/vault/.env.server
grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server   # expect one line, =0
```

No restart needed: the effective value was already 0.

## 4. Check the gateway answers from here

```bash
python3 /srv/vault/repo/ops/check_forge_gateway.py --env-file /srv/vault/.env.server
```

Expect `GET /api/me: HTTP 200`, `GET /health: HTTP 200` and `PASS`. If it
fails, stop here: nothing below can work.

## 5. Check out the PR branch beside the release

A git worktree: a second checkout sharing `/srv/vault/repo`'s history. Do
**not** switch `/srv/vault/repo` itself to the branch: `deploy.sh` runs from
that checkout and must stay on `main`.

```bash
git -C /srv/vault/repo fetch --prune origin
git -C /srv/vault/repo worktree add --detach "$HOME/vault-pr-43" origin/gateway-connector
git -C "$HOME/vault-pr-43" log -1 --oneline     # the PR's latest commit
```

Every new SSH session from here on needs this one line first, so the
ingest script runs the branch's code and not the deployed release's:

```bash
export VAULT_BACKEND_DIR="$HOME/vault-pr-43/backend"
```

The script prints `Code: .../vault-pr-43/backend (<sha> ...)` when it
starts. If it names `/srv/vault/current`, the line above was not run in
this shell.

## 6. Smoke test: a small batch

Uses a throwaway checkpoint, so it does not count towards the real run.

```bash
export VAULT_BACKEND_DIR="$HOME/vault-pr-43/backend"
CLICKUP_CHECKPOINT_FILE=/tmp/pr43-smoke.json \
  "$HOME/vault-pr-43/ops/clickup_ingest.sh" start --max-tasks 20 --max-ingests 3
```

You are attached to a tmux session. Within about 5 minutes you should see:

```
Listing tasks from the source (a few minutes on the gateway)...
[####.....] 12/20  60%  new 3  changed 0  same 9  threads 3  chunks 9  err 0 ...
...
Not finished: Run the same command to continue where it left off.
Ingest ended. Press Enter to close.
```

"Not finished" is correct here: the batch stopped at 3 pages by design.
`same` is tasks already indexed whose text has not changed, which proves
nothing is ingested twice. Press Enter, then:

```bash
rm -f /tmp/pr43-smoke.json /tmp/pr43-smoke.log
```

If `err` is above 0, read `/tmp/pr43-smoke.log` before going further.

## 7. The full ingest

```bash
export VAULT_BACKEND_DIR="$HOME/vault-pr-43/backend"
"$HOME/vault-pr-43/ops/clickup_ingest.sh" start
```

It lists the whole gateway (2 to 6 minutes, with a message saying so), then
works through about 4,700 tasks with a live bar and an ETA. Expect about 17
hours, then 30 to 60 minutes of closing re-checks. Press `Ctrl-b d` to leave
it running and log out if you like.

From any later SSH session:

```bash
export VAULT_BACKEND_DIR="$HOME/vault-pr-43/backend"
"$HOME/vault-pr-43/ops/clickup_ingest.sh" status    # the bar, from the checkpoint
"$HOME/vault-pr-43/ops/clickup_ingest.sh" attach    # the live screen (Ctrl-b d to leave)
"$HOME/vault-pr-43/ops/clickup_ingest.sh" log       # the detailed log, Ctrl-C to stop reading
"$HOME/vault-pr-43/ops/clickup_ingest.sh" stop      # stop after the current document
```

**If it stops for any reason** (you stopped it, SSH dropped, the VM
rebooted, the gateway went away), run the same `start` command again. It
prints `Resuming: N of M task(s) already done` and carries on from there.
Progress is in `/srv/vault/shared/clickup-full-ingest.json`, saved after every
task. A reboot also clears `/tmp`, but the worktree is in `$HOME` and the
checkpoint in `/srv/vault/shared`, so both survive it.

It is finished when the session shows `Full ingest complete.` and
`status` shows `state: finished`.

## 8. Check what went in

```bash
docker exec -i vault-postgres psql -U vault -d vault_db <<'SQL'
select collection, count(*) from internal_document_chunks group by 1;
select collection, count(*) from task_comments group by 1;
select collection, sensitivity, count(*) from ingested_documents
 where origin = 'clickup' group by 1, 2 order by 1, 2;
select metadata->>'clickup_evidence_tier' as tier, count(*) from ingested_documents
 where origin = 'clickup' and collection = 'clickup_comments' group by 1;
select count(*) as with_assignees from ingested_documents
 where origin = 'clickup' and metadata ? 'clickup_assignees';
SQL
```

What to expect, roughly (the runbook explains the arithmetic):

| Check | Before (2026-09-22) | After, approximately |
|---|---|---|
| `clickup_internal` chunks | 216 | 2,000 or more |
| `clickup_comments` chunks | 34 | 3,500 or more |
| sensitivity | all `client-confidential` (126 pages, 28 threads) | also `boilerplate` (Templates) and `restricted` (Scitecs) |
| evidence tiers | 8 high, 7 medium, 13 unlabelled | every new thread labelled; the 13 unlabelled ones were indexed before this PR and are relabelled only when their thread changes |
| with assignees | 0 | several hundred |

Then ask The Vault a few `/clickup` questions in the browser, for example who
worked on a named client's onboarding, or how a specific workflow was set
up. Answers come from the new pages straight away.

One limit while `main` is deployed: the **wording rules** that make the
writer present a low-evidence thread as unverified are in the branch, not in
the running API. The pages carry the `Evidence: low` label either way, but
to see the writer act on it, do section 9.

## 9. Optional: deploy the branch to test answers end to end

This replaces the live release with the branch for everyone using The Vault.
Do it only when a short restart is acceptable.

```bash
cd /srv/vault/repo
git status --short                                  # expect no output
git switch main && git pull --ff-only origin main   # deploy.sh runs from here
bash ops/deploy.sh origin/gateway-connector
```

It builds a release beside the live one, switches, and checks health, rolling
back by itself if health fails. Then, still in the same shell:

```bash
curl -s localhost:8000/api/health | python3 -m json.tool | grep '"status"'
```

To go back to `main` afterwards:

```bash
bash /srv/vault/repo/ops/deploy.sh --rollback      # the release before this one
# or, explicitly:
bash /srv/vault/repo/ops/deploy.sh                 # origin/main
```

Keep `CLICKUP_SYNC_ENABLED=0` while the branch is deployed for testing. Turn
the poller on only once the PR is merged and `main` is deployed (section 11).

## 10. If something goes wrong

- **Stop the ingest:** `"$HOME/vault-pr-43/ops/clickup_ingest.sh" stop`, or
  `tmux kill-session -t clickup-ingest` to end it at once. Nothing is left
  half-written.
- **The API misbehaves after section 9:** `bash /srv/vault/repo/ops/deploy.sh --rollback`.
- **The data is wrong:** the new pages are only in the ClickUp tables
  (`internal_document_chunks`, `task_comments`, `ingested_documents` where
  `origin = 'clickup'`, `task_attachments`). Restore the section 2 backup as
  described in `docs/vm-integration-testing.md` before re-running anything.

## 11. Clean up, and after the merge

When the test is over, remove the branch checkout. The checkpoint and the
data stay:

```bash
git -C /srv/vault/repo worktree remove "$HOME/vault-pr-43"
git -C /srv/vault/repo worktree prune
```

Once PR #43 is merged and `main` is deployed (by CI, or with
`bash /srv/vault/repo/ops/deploy.sh`):

1. The same script is at `/srv/vault/current/ops/clickup_ingest.sh`, and no
   `VAULT_BACKEND_DIR` is needed. A `start` then begins a fresh pass if the
   test run finished, and every unchanged task is a quick hash match.
2. Turn the hourly poll on so the index follows the gateway's nightly refresh:
   ```bash
   sed -i 's/^CLICKUP_SYNC_ENABLED=0$/CLICKUP_SYNC_ENABLED=1/' /srv/vault/.env.server
   grep -q '^CLICKUP_POLL_INTERVAL_SECONDS=' /srv/vault/.env.server \
     || echo 'CLICKUP_POLL_INTERVAL_SECONDS=3600' >> /srv/vault/.env.server
   sudo systemctl restart vault-api.service
   curl -s localhost:8000/api/health | python3 -m json.tool | grep clickup_sync   # "running"
   ```
