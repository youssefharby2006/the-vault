# Merging `gateway-connector` into `main` without losing the index

Written 2026-09-22 for whoever runs the merge and the deployment. Every
command runs on the VM as the `vault` user unless it says **on your machine**.

What this protects: the ClickUp index the first full ingest wrote on
2026-09-22. That is about 4,400 embedded chunks and roughly 17 hours of CPU
time on the VM, and **nothing in this merge regenerates it**. Re-embedding
costs another 17 hours, so every step below is arranged so the rows are never
the thing at risk.

---

## 0. Why the index survives the merge

Three facts, each checkable, and worth checking rather than trusting:

| Fact | How it was checked | Why it matters |
|---|---|---|
| The branch adds no database migration | `git diff --name-only origin/main...HEAD` lists no `.sql` file | `deploy.sh` applies `backend/src/db/migrations/*.sql` once each and records which ran. No new file means nothing to apply |
| The branch changes no dependency | the same diff lists no `pyproject.toml` and no `uv.lock` | the embedding model and the vector column are unchanged, so the stored vectors stay comparable |
| The table is already the renamed one | `main` renamed `clickup_chunks` to `internal_document_chunks`, and the branch carries that merge in its history | the rename already happened; the merge does not repeat it |

The branch changes the code that **writes** the index, not the shape of what
is written. The rows that are there stay there.

The real risks are operational, not structural, and the steps below close
each one:

1. a poll or a cleanup sweep running with different scope rules while the
   code changes underneath it,
2. a full ingest still running when the release directory is swapped,
3. a backfill scoped by `CLICKUP_ALLOWED_LIST_IDS`, which prunes everything
   outside the allowlist,
4. no backup when one of the above goes wrong.

---

## 1. On your machine, before anything touches the VM

### 1.1 Decide what to do with the uncommitted work

As of writing, the working copy of `gateway-connector` holds changes that are
**not committed** and would therefore not be part of the merge:

```
 M backend/src/api.py
 M backend/src/clickup/cleanup.py
 M backend/src/clickup/references.py
 M backend/src/clickup/sync.py
?? backend/src/clickup/source.py
```

That is a separate piece of work: a `clickup/source.py` that makes the
cleanup sweep and `/attachment` follow `CLICKUP_SOURCE` instead of always
building a ClickUp API client, plus a review-stage logging fix and a Slack
response profile. It is not in PR #43 as pushed.

Pick one, deliberately:

```bash
# on your machine, in the repo
git status --short

# EITHER: it is finished and tested, so it belongs in the merge
git add -A && git commit && git push origin gateway-connector
# then wait for CI to go green on the new commit before merging

# OR: it is unfinished, so park it and merge only what CI has tested
git stash push -u -m "clickup source split, WIP" && git stash list
```

Do not merge with these files sitting in the working copy unexplained. A
merge carries committed work only, and the half left behind is the half that
gets lost.

### 1.2 Confirm the branch is ready

```bash
git fetch --prune origin
git log --oneline origin/gateway-connector -1     # the tip CI tested
git log --oneline HEAD..origin/main               # expect no output
```

An empty second command means `main` is already merged into the branch, so
merging the branch into `main` is a fast-forward with nothing to resolve. If
it prints commits, merge `main` into the branch first and let CI run again.

Check CI on GitHub: the Actions tab, or the green check beside the branch
tip. **Only a commit with green CI gets merged**, because a push to `main`
can deploy itself (section 4.1).

---

## 2. On the VM: make the writers quiet

Everything in this section is reversible and changes no data.

### 2.1 Record where the VM is now

```bash
ssh vault@100.81.101.92     # from your machine, on the tailnet

readlink -f /srv/vault/current                 # write this sha down
git -C /srv/vault/repo status --short          # expect no output
git -C /srv/vault/repo branch --show-current   # expect main
systemctl is-active vault-api.service          # expect active
curl -s localhost:8000/api/health | python3 -m json.tool \
  | grep -E '"status"|clickup_sync|refresh_sweep'
```

The sha you wrote down is what a rollback returns to. Keep it somewhere
other than the scrollback.

### 2.2 Stop a running full ingest

`deploy.sh` stops the API before it swaps the release, so the API's own
poller is handled for you. It does **not** know about an ingest started by
hand in tmux, and the script's own comments say so.

```bash
/srv/vault/current/ops/clickup_ingest.sh status     # how far it got
tmux ls 2>/dev/null | grep clickup-ingest || echo "no ingest session"

# only if a session exists:
/srv/vault/current/ops/clickup_ingest.sh stop       # stops after the current document
```

Nothing is lost by stopping. Every settled task is recorded in
`/srv/vault/shared/clickup-full-ingest.json`, which lives outside the release
directory precisely so a deploy keeps it. Section 6.2 restarts it.

### 2.3 Confirm the API's poller is off, and unambiguous

```bash
grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server
```

The file has historically carried this key **twice**, `=1` then `=0`.
systemd uses the last line, so the effective value is off, but the file reads
as if it were on. Remove the misleading line:

```bash
sed -i '/^CLICKUP_SYNC_ENABLED=1$/d' /srv/vault/.env.server
grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server   # expect one line, =0
```

No restart is needed: the effective value did not change.

Why it stays off until after the deploy: the running `main` code does not
know the branch's scope rules (Templates at any status, blocked list names,
evidence tiers). A poll from the old code against the new index would treat
pages the branch indexed on purpose as pages the task no longer produces, and
remove them.

---

## 3. Back up, count, and set the tripwires

### 3.1 Take a verified backup

```bash
bash /srv/vault/current/ops/backup.sh
ls -lh /srv/vault/shared/backups/ | tail -3
```

Expect it to end with `Created /srv/vault/shared/backups/vault-<time>.dump`.
The script dumps through the container, checks the archive, restores it into
a throwaway database, queries it, drops that database, and only then keeps
the file. A dump failing either check is deleted rather than kept as a false
comfort.

**Do not continue without that line.** It is what turns "the index was
emptied" from a 17 hour problem into a ten minute one.

### 3.2 Count what you have, and keep the numbers

```bash
PGU=$(sed -n 's/^POSTGRES_USER=//p' /srv/vault/.env.server | head -1)
PGD=$(sed -n 's/^POSTGRES_DB=//p' /srv/vault/.env.server | head -1)

docker exec -i vault-postgres psql -U "$PGU" -d "$PGD" <<'SQL' | tee /srv/vault/shared/index-count-before.txt
select collection, count(*) from internal_document_chunks group by 1 order by 1;
select collection, count(*) from task_comments group by 1 order by 1;
select origin, collection, count(*) from ingested_documents group by 1,2 order by 1,2;
select to_regclass('clickup_chunks') as legacy_table,
       to_regclass('internal_document_chunks') as current_table;
SQL
```

Two things to read in that output:

- the chunk counts, which section 5.3 compares against,
- the last query: **exactly one** of the two table names must be non-null.
  If both exist, stop. The schema step refuses to run with both present, by
  design, and reconciling them is a separate job with the team.

### 3.3 Set the removal tripwire

`CLICKUP_MAX_REMOVALS_PER_POLL` is `0` by default, and `0` means no ceiling.
A ceiling turns a mis-scoped poll from a silent deletion into a loud refusal:
the poll logs an error, leaves those documents in place, and tries again on a
later pass once the configuration is fixed.

```bash
grep -q '^CLICKUP_MAX_REMOVALS_PER_POLL=' /srv/vault/.env.server \
  && sed -i 's/^CLICKUP_MAX_REMOVALS_PER_POLL=.*/CLICKUP_MAX_REMOVALS_PER_POLL=50/' /srv/vault/.env.server \
  || echo 'CLICKUP_MAX_REMOVALS_PER_POLL=50' >> /srv/vault/.env.server

grep -n '^CLICKUP_MAX_REMOVALS_PER_POLL=' /srv/vault/.env.server
```

50 is a tripwire, not a policy: a routine poll removes a handful of pages at
most. Leave it there for the first week of polling, then decide whether to
keep it.

### 3.4 Confirm no allowlist is set

```bash
grep -n '^CLICKUP_ALLOWED_LIST_IDS=' /srv/vault/.env.server   # expect the key with nothing after =
```

This is the setting that emptied 54 of 58 documents on 2026-09-16. A `--full`
run with an allowlist set treats every task outside the list as out of scope
and prunes it. If that key has a value, clear it before any full run, and
scope a backfill with `--max-tasks` and `--max-ingests` instead.

### 3.5 Add the branch's new settings

They are optional: the code carries the same defaults, and a key missing from
the environment file means the default applies. Write them in anyway, so an
operator reading the file sees the scope rules rather than having to read
`clickup/config.py`.

```bash
cat >> /srv/vault/.env.server <<'ENV'

# Added with PR #43 (gateway ingestion by category). Defaults live in
# backend/src/clickup/config.py; these lines make them visible.
CLICKUP_BLOCKED_LIST_NAMES=Admin,Imported from Spreadsheet
CLICKUP_BLOCKED_SPACE_IDS=54026097
CLICKUP_REFERENCE_SPACE_IDS=60294245
CLICKUP_RESTRICTED_SPACE_IDS=90113843989
CLICKUP_FINISHED_STATUSES=done
CLICKUP_MIN_EVIDENCE_TIER=low
CLICKUP_CHECKPOINT_FILE=/srv/vault/shared/clickup-full-ingest.json
CLICKUP_POLL_INTERVAL_SECONDS=3600
CLICKUP_GATEWAY_SKIP_UNCHANGED=1
CLICKUP_GATEWAY_OVERLAP_HOURS=24
ENV

grep -n '^CLICKUP_BLOCKED_SPACE_IDS=\|^CLICKUP_FINISHED_STATUSES=' /srv/vault/.env.server
```

If one of these keys was already in the file, the appended copy wins, because
systemd takes the last line. The second command shows duplicates; delete the
older line when the two disagree.

One value contains a space (`Admin,Imported from Spreadsheet`). That is fine
for systemd and for `ops/clickup_ingest.sh`, which reads the file line by
line. It is not fine for `source`; see section 8.

---

## 4. Merge

### 4.1 Know whether the merge deploys itself

Check the repository variable `VAULT_DEPLOY_ENABLED` on GitHub, under
Settings, Secrets and variables, Actions.

If it is `true`, a push to `main` runs frontend CI, then backend CI, then
deploys the tested sha to the VM on its own, as a transient
`vault-deploy-<sha>.service` unit. If it is anything else, nothing deploys
until you run `deploy.sh` yourself.

Either way sections 2 and 3 must already be done, because an automatic
deployment starts within minutes of the merge and does not wait for you.

### 4.2 Merge the pull request

Merge PR #43 on GitHub. That is the route to prefer: it records the review
and it is what CI gates on.

If you merge from a terminal instead, do it **on your own machine**, never in
`/srv/vault/repo`:

```bash
# on your machine
git fetch --prune origin
git switch main
git pull --ff-only origin main
git merge --ff-only origin/gateway-connector    # fast-forward, nothing to resolve
git push origin main
```

`--ff-only` on both lines is the safety: if either refuses, something moved
that you have not read yet, and the right response is to look rather than to
force.

`/srv/vault/repo` is a deployment source, not a development checkout. It must
stay on `main` and clean, because `deploy.sh` runs from that copy and the CI
deploy refuses outright when it is dirty or on another branch.

---

## 5. Deploy on the VM

### 5.1 If CI deploys for you

Watch it:

```bash
systemctl list-units 'vault-deploy-*' --all
sudo journalctl -u "vault-deploy-$(git -C /srv/vault/repo rev-parse origin/main)" -f
```

`Ctrl-C` stops watching the log. It does not stop the deployment.

### 5.2 If you deploy by hand

```bash
cd /srv/vault/repo
git status --short                 # expect no output
git fetch --prune origin
git pull --ff-only origin main
git log -1 --oneline               # the merge commit
bash ops/deploy.sh                 # no argument means origin/main
```

To pin it to the exact commit CI tested, pass it: `bash ops/deploy.sh <sha>`.

What happens, in order: preflight reads `/srv/vault/.env.server` and refuses
on anything missing, changing nothing; a new release directory is exported
from the repo and gets its own virtualenv and its own built UI beside the
running one; Postgres and Ollama are started or confirmed; **the API is
stopped**; migrations run (none are new here); the `current` symlink is
swapped by rename; the unit files are reinstalled from the new release; the
API and, if installed, the Slack app restart; the health endpoint is polled
for up to 150 seconds. If activation or health fails, the previous release is
reactivated automatically.

Expect a few minutes for the build: `uv sync`, the sanitizer weight check,
`npm ci` and the UI build. The live service keeps answering throughout,
until the short restart at the end.

### 5.3 Verify, including the numbers

```bash
git -C /srv/vault/repo rev-parse origin/main    # compare with the next line
readlink -f /srv/vault/current                  # must end in that sha

curl -s localhost:8000/api/health | python3 -m json.tool \
  | grep -E '"status"|generation|graph_ready|frontend|clickup_sync|auth_enforced'

sudo journalctl -u vault-api --since "15 min ago" -p err --no-pager
```

Expect `"status": "ok"`, `"frontend": true`, and no error entries. Then the
count that matters:

```bash
PGU=$(sed -n 's/^POSTGRES_USER=//p' /srv/vault/.env.server | head -1)
PGD=$(sed -n 's/^POSTGRES_DB=//p' /srv/vault/.env.server | head -1)

docker exec -i vault-postgres psql -U "$PGU" -d "$PGD" <<'SQL' | tee /srv/vault/shared/index-count-after.txt
select collection, count(*) from internal_document_chunks group by 1 order by 1;
select collection, count(*) from task_comments group by 1 order by 1;
select origin, collection, count(*) from ingested_documents group by 1,2 order by 1,2;
SQL

diff /srv/vault/shared/index-count-before.txt /srv/vault/shared/index-count-after.txt \
  && echo "IDENTICAL: the deploy touched no rows"
```

The two files should be identical. A deployment changes code, not rows. If
they differ, stop and read section 7 before running anything else.

Last, ask a question that can only be answered from the ingested material. In
the browser, sign in and ask a `/clickup` question about a client's
onboarding, or `/comments` about a task you know has a discussion. An answer
with citations means the index, the retrieval and the new code all agree.

---

## 6. Turn the background work back on

### 6.1 The hourly poll

```bash
sed -i 's/^CLICKUP_SYNC_ENABLED=0$/CLICKUP_SYNC_ENABLED=1/' /srv/vault/.env.server
grep -n '^CLICKUP_SYNC_ENABLED=\|^CLICKUP_POLL_INTERVAL_SECONDS=' /srv/vault/.env.server
sudo systemctl restart vault-api.service
curl -s localhost:8000/api/health | python3 -m json.tool | grep clickup_sync
```

Expect `"clickup_sync": "running"`. The value `enabled-but-stopped` is the
one to act on: it means the loop was asked to run and is not running, so
documents are quietly not arriving.

The poll is cheap by design. The gateway is a nightly snapshot, so a poll
against a snapshot already read costs one request and does nothing. Only the
first poll after the mirror's 02:00 refresh does real work.

Watch the first real one:

```bash
sudo journalctl -u vault-api -f | grep -i clickup
```

The summary line names what it did: `seen`, `eligible`, `inserted`,
`replaced`, `unchanged`, `removed`. A `removed` count above a handful on a
routine poll is worth reading the lines above it for.

### 6.2 Resume the full ingest, if it had not finished

```bash
/srv/vault/current/ops/clickup_ingest.sh status
/srv/vault/current/ops/clickup_ingest.sh start      # resumes from the checkpoint
```

`start` now runs the deployed release, so no `VAULT_BACKEND_DIR` override is
needed and none should be set. The script prints the code directory it uses
on its first line; if that names a worktree under `$HOME`, the override is
still exported in that shell.

A resumed run skips every task already recorded as settled without reading it
from the gateway. If the previous run finished, `start` begins a fresh pass
that hash-compares everything and writes only what changed, which is cheap:
an unchanged task costs one lookup and no embedding.

Budget, measured on this VM: about 12.4 seconds per chunk that actually
changes, so hours equals chunks divided by 290. While it runs, answers are
slower, because every question needs an embedding from the same Ollama.

### 6.3 Remove the test worktree, if one is left

```bash
git -C /srv/vault/repo worktree list
git -C /srv/vault/repo worktree remove "$HOME/vault-pr-43"
git -C /srv/vault/repo worktree prune
```

The data and the checkpoint stay. Only the second checkout goes.

---

## 7. When something goes wrong

| Symptom | What it means | What to do |
|---|---|---|
| Preflight refuses (`Replace every CHANGE_ME`, `VM releases require ...`) | a setting is missing from `.env.server` | add it and deploy again; nothing was changed |
| `Another Vault deployment is already running.` | another `deploy.sh` holds the lock | wait; CI and a hand deploy serialize on the same lock |
| `Activation failed or was interrupted` | health did not come back, and the previous release was reactivated | `sudo journalctl -u vault-api -n 80`; an expired Claude login is the usual cause |
| `Both document tables exist` | `clickup_chunks` and `internal_document_chunks` are both present | stop, and reconcile with the team; this is refused rather than guessed for a reason |
| The counts in 5.3 dropped | something pruned documents | stop every writer (2.2 and 2.3), then restore the dump from 3.1 |
| `git pull --ff-only` refuses on the VM | the checkout has its own commits or edits | read `git -C /srv/vault/repo status` and `git log origin/main..`; decide with the team, never force |

Roll the code back:

```bash
bash /srv/vault/repo/ops/deploy.sh --rollback     # the release before this one
bash /srv/vault/repo/ops/deploy.sh <sha>          # or a specific main commit
```

A rollback switches code and unit files. It does not restore data and does
not undo a poll's deletions.

Restoring data is a separate and heavier decision. Stop every writer first:

```bash
/srv/vault/current/ops/clickup_ingest.sh stop 2>/dev/null || true
sudo systemctl stop vault-api
# then restore the dump, following docs/vm-integration-testing.md
```

---

## 8. Things that destroy the index

None of these belongs to any procedure above. They are listed so nobody
reaches for them under pressure.

- `docker compose ... down -v`, or `docker volume rm the-vault_postgres_data`.
  The `-v` removes the named volume, which **is** the database. A plain
  `down`, `stop` or `restart` does not.
- A `--full` ingest with `CLICKUP_ALLOWED_LIST_IDS` set. Every task outside
  the list is treated as out of scope and pruned.
- `set -a; . /srv/vault/.env.server`. One value contains a space, so the
  shell runs the rest of that line as a command. Read the file with `grep`
  and `sed`, or let `ops/clickup_ingest.sh` parse it.
- `git reset --hard` in `/srv/vault/repo` to make a pull work. Read what is
  there first: it is the copy of `deploy.sh` that runs.
- Deleting `/srv/vault/shared/clickup-full-ingest.json` to start clean. It is
  the resume point for a 17 hour run. `clickup_ingest.sh restart` is the
  supported way to discard it, and it is rarely the right move.

---

## Related pages

- [deploying-from-main.md](deploying-from-main.md), the deployment routine
- [gateway-ingestion-runbook.md](gateway-ingestion-runbook.md), what a full ingest costs and how to run it
- [clickup-gateway-polling.md](clickup-gateway-polling.md), keeping the index current
- [testing-pr-43-on-the-vm.md](testing-pr-43-on-the-vm.md), the pre-merge test this follows
- [vm-operations-guide.md](vm-operations-guide.md), every service on the VM and how to work it
