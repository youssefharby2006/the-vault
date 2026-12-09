# Running The Vault on the VM: the operator's guide

Written for whoever keeps The Vault running, including someone who has never
administered a Linux server. It explains what each moving part is, what every
command does, and what the output means. Nothing here assumes you already
know systemd, Docker or the layout of the machine.

Read section 1 and section 2 once. After that, sections 4 to 13 are reference:
find the thing you need, copy the command, read what it prints.

| | |
|---|---|
| Written | 2026-09-22 |
| Applies to | the Proxmox VM (Debian 13, 12 GB RAM, 4 cores, no GPU), reachable on the company tailnet only |
| You are | the `vault` user on that machine |
| Related | [deploying-from-main.md](deploying-from-main.md), [gateway-ingestion-runbook.md](gateway-ingestion-runbook.md), [clickup-gateway-polling.md](clickup-gateway-polling.md), [merging-the-gateway-branch.md](merging-the-gateway-branch.md) |

---

## 1. The map: what actually runs

The Vault is not one program. It is two long-running programs on the machine
itself, two programs inside containers, a few scheduled jobs, and several
background loops that live inside the API process.

```
   your browser  --HTTPS over the tailnet-->  Tailscale Serve
                                                    |
                                                    v
                              vault-api  (host process, systemd, port 8000)
                                |         serves the website and answers questions
                                |
        +-----------------------+------------------------+------------------+
        |                       |                        |                  |
        v                       v                        v                  v
   vault-postgres          vault-ollama            Claude Code CLI      Forge gateway
   (container, 5432)       (container, 11434)      (leaves the machine) (read-only ClickUp
   the database and        turns text into                              mirror on the tailnet)
   the vector index        numbers to search with

   vault-slack  (host process, systemd)  ->  asks vault-api the same questions from Slack
```

| Piece | What it is | Where it runs | Name to use in commands |
|---|---|---|---|
| The API | The Vault itself: the website, the question answering, the background ingestion loops | a process on the machine, managed by systemd | `vault-api.service` |
| The Slack app | Listens to Slack, forwards questions to the API | a process on the machine, managed by systemd | `vault-slack.service` |
| PostgreSQL | The database. Holds the corpus, the vector index, accounts, conversations | a Docker container | `vault-postgres` |
| Ollama | Turns text into vectors (embeddings) so questions can be matched to passages | a Docker container | `vault-ollama` |
| Model puller | Downloads the embedding model once, then exits. Seeing it "exited" is correct | a Docker container | `vault-ollama-models` |
| Health check | Every five minutes, asks the API whether it is well and alerts on a change | a systemd timer, if installed | `vault-health.timer` |
| Nightly backup | Dumps the database, verifies the dump, keeps 14 days | a systemd timer, if installed | `vault-backup.timer` |
| Monitoring | Node Exporter, Prometheus and Grafana, if installed | a host service plus a second Compose project | `node-exporter.service` |
| Full ClickUp ingest | A long job you start by hand when the whole workspace needs reading | a program inside a tmux session | `ops/clickup_ingest.sh` |

Generation (the writing of the answer) does not run on this machine. It goes
through the Claude Code CLI, which the API runs as a subprocess. Embedding
does run here, on the CPU, which is why it is slow and why it matters.

---

## 2. The words

You do not need to be fluent in these. You need to know what they refer to
when a command prints one.

**systemd** is Debian's manager for long-running programs. It starts them at
boot, restarts them if they crash, and keeps their logs. Instead of running a
program in a terminal and hoping nobody closes the window, you describe the
program once in a *unit file* and systemd takes care of the rest.

**A unit** is one of those descriptions. A unit ending in `.service` is a
program. A unit ending in `.timer` is a schedule that starts a service at
given times, which is systemd's version of a cron job. The Vault's unit files
live in the repository, at `ops/vault-api.service` and
`ops/vault-slack.service`, and a deployment installs them into
`/etc/systemd/system/`.

**systemctl** is the command you talk to systemd with. `systemctl status X`
asks how X is doing, `sudo systemctl restart X` restarts it.

**The journal** is systemd's log store: every line the programs print, with
timestamps, searchable, kept across restarts. **journalctl** is how you read
it. There is no need to hunt for log files for the services; the journal has
them all.

**Docker** runs a program together with everything it needs, in a sealed box
called a **container**, built from a read-only template called an **image**.
The Vault runs PostgreSQL and Ollama this way so that their exact versions are
pinned and nobody has to install them by hand.

**A volume** is the container's permanent storage. Containers are disposable;
volumes are not. `postgres_data` is the volume holding the entire database,
which is why the one destructive Docker flag to fear is `-v` on
`docker compose down`.

**Docker Compose** describes several containers in one file. The Vault's is
`compose.server.yml`, and the `docker compose` command needs to be told which
file and which environment file to read, which is why the commands below look
long.

**The release directory and the `current` symlink.** Every deployment exports
the code into a fresh directory named after its git commit, under
`/srv/vault/releases/`, builds it there, and then points the symlink
`/srv/vault/current` at it. A symlink is a signpost, not a copy. So
"deploying" is mostly "build a new one beside the old one, then move the
signpost", and "rolling back" is "move the signpost back". Everything that
must survive a deployment lives in `/srv/vault/shared/` instead.

**The environment file** `/srv/vault/.env.server` holds every setting and
every secret, one `KEY=value` per line. systemd hands it to the programs when
they start. It is readable only by the `vault` user, it is never in git, and
a program only sees changes to it when it restarts.

**tmux** keeps a terminal session alive on the server after you disconnect.
The long ClickUp ingest runs inside one, so closing your laptop does not kill
a 17 hour job.

**127.0.0.1, or loopback**, means "this machine only". The API, the database
and Ollama all listen there, so nothing on the network can reach them
directly. The only way in is Tailscale Serve, which terminates HTTPS on the
tailnet and forwards to the API.

**sudo** runs one command as the administrator. Starting and stopping
services needs it. Reading things usually does not.

---

## 3. Connect, and the sixty-second check

From your own machine, on the tailnet:

```bash
ssh vault@100.81.101.92
```

### Am I still on the server, and where?

A terminal window looks the same whether you are on the VM or back on your own
machine, and `cd` only moves you inside whichever machine the shell belongs to.
When in doubt, ask it:

```bash
hostname                 # the VM's name. Your laptop's name means the session ended
whoami                   # expect: vault
pwd                      # the directory this shell is in right now
echo "$SSH_CONNECTION"   # prints two addresses and two ports inside SSH, nothing outside it
```

`hostname; whoami; pwd` on one line answers all three at once. If the shell
does not respond at all, the connection has dropped without saying so: press
Enter, and if nothing happens, type `~.` (tilde then full stop) to close the
dead session, then `ssh` in again.

A dropped connection kills whatever was running in that window, which is why
the long ingest runs inside tmux (section 8). After reconnecting,
`tmux ls` shows whether it is still going.

Then, on the VM, this block answers "is everything alright" in one go:

```bash
systemctl is-active vault-api.service vault-slack.service     # expect: active (once per unit)
docker ps --format 'table {{.Names}}\t{{.Status}}'            # expect vault-postgres and vault-ollama, healthy
curl -s localhost:8000/api/health | python3 -m json.tool      # the API's own verdict
df -h /                                                       # disk: releases and backups live here
free -h                                                        # memory: 12 GB total on this VM
```

What to read in the health output:

| Field | Healthy value | What it means when it is not |
|---|---|---|
| `status` | `ok` | `degraded` means generation is unreachable or the answer graph did not build. Usually an expired Claude login |
| `generation` | `true` | the Claude CLI did not answer. Log in again as `vault` (section 13) |
| `generation_backend` | `claude` | `ollama` means answers are being written on this machine, which is slow |
| `graph_ready` | `true` | startup failed before the answer flow was assembled. Read the journal |
| `retriever_loaded` | `true` | the database connection failed at startup |
| `frontend` | `true` | the website was not built into this release. The page will 404 |
| `clickup_sync` | `running` or `disabled` | **`enabled-but-stopped` is the one to act on**: it was asked to run and is not, so new ClickUp material is silently not arriving |
| `notion_sync` | `running` or `disabled` | same meaning |
| `refresh_sweep` | `scheduled` or `disabled` | same meaning, for the weekend corpus refresh |
| `auth_enforced` | `true` | `false` means the answering endpoints are open to anyone who can reach the machine |
| `attachment_reader` | `ready` or `disabled` | `enabled-but-unavailable` means `/attachment` will tell users it is switched off |

`curl` fetches a URL and prints the reply. `python3 -m json.tool` reformats
the reply so a person can read it. Neither changes anything.

---

## 4. Working a service: start, stop, restart, status, logs

Everything in this section works for `vault-api` and `vault-slack`. Replace
the name as needed.

```bash
# Is it running, and since when?
systemctl status vault-api                # a paragraph plus the last few log lines; press q to leave
systemctl is-active vault-api             # one word: active, inactive or failed
systemctl is-enabled vault-api            # does it start automatically at boot? expect: enabled

# Make it re-read code and settings (a few seconds of downtime)
sudo systemctl restart vault-api

# Stop it, and start it again later
sudo systemctl stop vault-api
sudo systemctl start vault-api

# Read its log
sudo journalctl -u vault-api -n 100 --no-pager        # the last 100 lines
sudo journalctl -u vault-api -f                       # follow live; Ctrl-C stops watching, not the service
sudo journalctl -u vault-api --since "1 hour ago"     # by time
sudo journalctl -u vault-api -p err --since today     # errors only
sudo journalctl -u vault-api | grep -i clickup        # one subject
```

The flags, once: `-u` picks the unit, `-n` limits the number of lines, `-f`
follows new lines as they arrive, `-p err` filters by priority, `--no-pager`
prints straight out instead of opening a scrolling view.

**Restart, stop and start are safe.** The API finishes what it can, and both
units are configured to come back automatically if they ever crash. A restart
interrupts any in-flight answer and any background poll; the poll resumes from
its stored cursor and loses nothing.

A restart is needed after: changing `/srv/vault/.env.server`, or wanting a
background loop to pick up a new setting. It is **not** needed after a
deployment, which restarts both units itself.

### The Slack app

```bash
systemctl status vault-slack
sudo journalctl -u vault-slack -n 50 --no-pager
```

It opens an outbound connection to Slack and keeps it open, so it needs no
port and nothing inbound. If it is missing entirely
(`Unit vault-slack.service could not be found`), Slack was never installed on
this machine, which is a valid state. See
[slack-vm-deployment.md](slack-vm-deployment.md).

---

## 5. Working the containers: PostgreSQL and Ollama

Compose needs two paths every time: the environment file and the compose file.
Define this shortcut once per session, and the rest of the section is short:

```bash
vc() { docker compose --env-file /srv/vault/.env.server \
        -f /srv/vault/current/compose.server.yml "$@"; }
```

```bash
vc ps                     # what is running, and whether the health check passes
vc logs --tail 50 postgres
vc logs -f ollama         # follow; Ctrl-C to stop watching
vc restart postgres       # a few seconds; the API reconnects on its own
vc up -d                  # start anything that is not running. Safe to run when all is well
vc stop                   # stop the containers, keep everything
vc down                   # stop and remove the containers, keep the volumes
```

Without the shortcut, the same commands work through Docker directly:

```bash
docker ps
docker logs --tail 50 vault-postgres
docker restart vault-ollama
docker stats --no-stream            # live memory and CPU per container
```

**`vc down -v` is the one command that destroys The Vault.** The `-v` removes
the volumes, and the volumes are the database: the corpus, the ClickUp index,
every account and every conversation. There is no undo other than the nightly
backup. Plain `down`, `stop` and `restart` are all safe.

`vault-ollama-models` showing `Exited (0)` is correct: it downloads the
embedding model and then finishes.

Check the embedding model is loaded:

```bash
curl -s localhost:11434/api/tags | grep -o 'qwen3-embedding[^"]*'
```

The first embedding after a restart takes about 50 seconds while the model
loads into memory. Later ones take a fraction of a second. The container is
configured to keep it resident, so this should happen once.

---

## 6. The background loops inside the API

These are not separate services, and `systemctl` knows nothing about them.
They are loops inside the API process, switched on by settings and visible in
`/api/health` and in the journal. To change one: edit
`/srv/vault/.env.server`, then `sudo systemctl restart vault-api`.

| Loop | Setting | What it does | Health field |
|---|---|---|---|
| ClickUp poll | `CLICKUP_SYNC_ENABLED=1`, interval `CLICKUP_POLL_INTERVAL_SECONDS` | Reads the gateway mirror for changed tasks and indexes them | `clickup_sync` |
| ClickUp cleanup sweep | runs inside the poll, once a day in the weekend window | Removes tasks the mirror no longer has, after three misses across 72 hours | in the poll's log lines |
| Notion sync | `NOTION_SYNC_ENABLED=1`, interval `NOTION_POLL_INTERVAL_SECONDS` | The same shape, for Notion pages | `notion_sync` |
| Weekend corpus refresh | `REFRESH_ENABLED=1`, days `REFRESH_DAYS=4,5` (Friday and Saturday, `TZ=Africa/Cairo`) | Re-checks the HubSpot documentation, re-indexing only what changed | `refresh_sweep` |
| Session and rate-limit cleanup | runs with the weekend window | Removes dead sessions and spent rate-limit counters. The audit trail is kept | none |

Watch them:

```bash
sudo journalctl -u vault-api -f | grep -iE 'clickup|notion|refresh'
curl -s localhost:8000/api/health | python3 -m json.tool \
  | grep -E 'clickup_sync|notion_sync|refresh_sweep'
```

A ClickUp poll prints one summary line: `seen`, `eligible`, `inserted`,
`replaced`, `unchanged`, `removed`, plus any errors under it. Most polls do
nothing at all, on purpose: the gateway refreshes nightly at 02:00, so a poll
that finds the same snapshot it already read costs one request and stops.

Turn the poll on:

```bash
sed -i 's/^CLICKUP_SYNC_ENABLED=0$/CLICKUP_SYNC_ENABLED=1/' /srv/vault/.env.server
sudo systemctl restart vault-api
curl -s localhost:8000/api/health | python3 -m json.tool | grep clickup_sync
```

Turn it off, for instance before a large manual ingest:

```bash
sed -i 's/^CLICKUP_SYNC_ENABLED=1$/CLICKUP_SYNC_ENABLED=0/' /srv/vault/.env.server
sudo systemctl restart vault-api
```

---

## 7. The scheduled jobs (systemd timers)

A timer is systemd's cron: a schedule that runs a one-shot service. Two are
described in the deployment plan, `vault-health.timer` (every five minutes)
and `vault-backup.timer` (nightly at 03:00). They are installed by hand, so
**check whether this machine actually has them** rather than assuming:

```bash
systemctl list-timers --all | grep -i vault    # nothing printed means they are not installed
```

If they are there:

```bash
systemctl status vault-health.timer          # when it last ran and when it runs next
sudo systemctl start vault-backup.service    # run the backup now, without waiting for tonight
sudo journalctl -u vault-backup.service -n 30 --no-pager
```

If they are not, install them from
[vm-mvp-deployment-plan.md](vm-mvp-deployment-plan.md) section 12 and 13, and
until then run `ops/backup.sh` by hand (section 11) on any day that matters.

The health timer exists for one specific failure: the Claude Code login
expiring. When that happens the process stays up, systemd stays green, and
every question fails. Only `/api/health` notices, which is what the timer
reads. It alerts only when the status changes, and posts to Slack when
`VAULT_ALERT_WEBHOOK` is set.

---

## 8. The long ClickUp ingest

This is the only routine job you start by hand. It reads the whole ClickUp
workspace through the gateway and writes about 4,400 chunks. It takes about
17 hours, because each chunk is embedded on the CPU at roughly 12 seconds.
The rule of thumb: hours equals chunks divided by 290.

```bash
/srv/vault/current/ops/clickup_ingest.sh start            # start or resume, and watch
/srv/vault/current/ops/clickup_ingest.sh start --max-ingests 50   # a small batch first
/srv/vault/current/ops/clickup_ingest.sh status           # how far it got, from any shell
/srv/vault/current/ops/clickup_ingest.sh attach           # watch a running one again
/srv/vault/current/ops/clickup_ingest.sh log              # the detailed per-request log
/srv/vault/current/ops/clickup_ingest.sh stop             # stop after the current document
/srv/vault/current/ops/clickup_ingest.sh restart          # discard the checkpoint, start over
```

While watching, the progress bar looks like this:

```
[##############............] 1,240/3,840  32%  new 812  changed 3  same 425  chunks 2,960  err 0  11.8 tasks/min  ETA 3h40m
```

**tmux, the two keys you need.** `Ctrl-b` then `d` detaches: the job keeps
running, you get your shell back. `attach` brings the bar back. Closing the
SSH window does the same thing as detaching.

**Stopping is always safe.** Every settled task is written to
`/srv/vault/shared/clickup-full-ingest.json` as it goes, which is outside the
release directory so deployments keep it. `start` resumes from there and skips
what is done without re-reading it. At most the one task in flight is redone,
and its database write is atomic, so nothing is ever half-written.

Two rules that come from real damage:

- **Stop the ingest before a deployment.** The deployment stops the API for
  you, but it does not know about a tmux job, and it will swap the release
  directory underneath it.
- **Never run a full ingest with `CLICKUP_ALLOWED_LIST_IDS` set.** Every task
  outside the allowlist is then treated as out of scope and pruned. That
  emptied 54 of 58 documents on 2026-09-16. Scope a partial run with
  `--max-tasks` and `--max-ingests` instead.

---

## 9. Updating: deploy, verify, roll back

### What a deployment does

In order: read and check `/srv/vault/.env.server`; export the chosen commit
into `/srv/vault/releases/<sha>`; build its virtualenv and its website there;
start or confirm the containers; **stop the API**; apply any new database
migration; swap the `current` symlink by rename; reinstall the unit files from
that release; restart the API and the Slack app; poll `/api/health` for up to
150 seconds. If activation or health fails, the previous release is brought
back automatically.

The live service keeps answering throughout the build, which is the slow part.
Only the restart at the end is downtime, a few seconds to a minute.

### Deploying

```bash
cd /srv/vault/repo
git status --short            # expect no output. This checkout must stay clean and on main
git pull --ff-only origin main
bash ops/deploy.sh            # no argument: deploy the tip of main
bash ops/deploy.sh <sha>      # or one specific commit
```

The copy of `deploy.sh` that runs is the one in `/srv/vault/repo`, not the one
inside the release it builds. A script cannot update itself mid-run. So pull
that checkout before every deployment, and keep it on `main`.

Only deploy a commit whose CI passed. If `VAULT_DEPLOY_ENABLED` is `true` on
GitHub, pushes to `main` deploy themselves after CI, as a transient unit:

```bash
systemctl list-units 'vault-deploy-*' --all
sudo journalctl -u vault-deploy-<sha> -f
```

### Verifying

```bash
git -C /srv/vault/repo rev-parse origin/main     # compare these two
readlink -f /srv/vault/current                   # must end in that sha
curl -s localhost:8000/api/health | python3 -m json.tool | grep -E '"status"|frontend'
sudo journalctl -u vault-api --since "15 min ago" -p err --no-pager
cat /srv/vault/shared/deployed-versions.txt      # what was deployed, and with which tool versions
```

### Rolling back

```bash
bash /srv/vault/repo/ops/deploy.sh --rollback    # the release before the current one
bash /srv/vault/repo/ops/deploy.sh <sha>         # or any main commit you name
```

A rollback switches code and unit files and restarts the services. **It does
not restore data.** Three releases are kept
(`ls -1 /srv/vault/releases/`); an older commit has to be rebuilt, which
takes the usual few minutes.

### When a deployment refuses

| Message | Meaning | What to do |
|---|---|---|
| `Missing /srv/vault/.env.server` | the environment file is gone | restore it; nothing runs without it |
| `Replace every CHANGE_ME value` | a placeholder was never filled in | fill it in and deploy again |
| `POSTGRES_PASSWORD and the password inside DATABASE_URL disagree` | the password is written twice and the copies drifted | make them match |
| `CLAUDE_COMMAND must be an absolute path` / `is not executable` | the Claude CLI moved | fix the path in the environment file |
| `must be pinned to an immutable sha256 digest` | a container image was changed to a floating tag | pin it back |
| `VM releases require AUTH_ENFORCE=1` and similar | a safety setting was switched off | switch it back on |
| `Another Vault deployment is already running.` | another deployment holds the lock | wait for it |
| `Activation failed or was interrupted` | health did not return; the previous release was restored | read `sudo journalctl -u vault-api -n 80` |

A refused preflight changes nothing at all. That is the point of it.

---

## 10. The environment file

`/srv/vault/.env.server` is the single place settings and secrets live. It is
not in git, it is not inside a release, and it is readable only by `vault`.

### Reading it safely

```bash
ls -l /srv/vault/.env.server                    # expect -rw------- and owner vault
grep -c . /srv/vault/.env.server                # how many lines
grep -n '^CLICKUP_' /srv/vault/.env.server      # one family of settings
grep -n '^AUTH_ENFORCE=\|^GENERATION_BACKEND=' /srv/vault/.env.server
sed -n 's/^POSTGRES_USER=//p' /srv/vault/.env.server | head -1    # one value
```

**Never run `source /srv/vault/.env.server` or `set -a; . /srv/vault/.env.server`.**
At least one value contains a space
(`CLICKUP_BLOCKED_LIST_NAMES=Admin,Imported from Spreadsheet`), and the shell
would run the words after the space as a command. systemd does not work that
way, and neither does `ops/clickup_ingest.sh`, which parses the file line by
line on purpose.

Do not `cat` the whole file into a terminal you are sharing or into a ticket.
It contains the database password, the gateway key and the Slack tokens.

### Checking for the classic mistake: a key set twice

systemd uses the **last** line for a repeated key, so a file can read as if a
setting is on while the service sees it off. `CLICKUP_SYNC_ENABLED` has been
in that state before.

```bash
grep -oE '^[A-Z_]+=' /srv/vault/.env.server | sort | uniq -d    # any key listed here appears twice
grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server
```

### Changing a setting

```bash
cp /srv/vault/.env.server /srv/vault/.env.server.bak-$(date +%F)   # a copy first
sed -i 's/^LOG_LEVEL=INFO$/LOG_LEVEL=DEBUG/' /srv/vault/.env.server   # change one line
grep -n '^LOG_LEVEL=' /srv/vault/.env.server                          # read it back
sudo systemctl restart vault-api.service                              # only now does it take effect
```

Adding a new key: `echo 'KEY=value' >> /srv/vault/.env.server`, then check for
duplicates as above.

When a release adds settings, they are added to `.env.server.example` in the
repository. Compare the two before a deployment:

```bash
diff <(grep -oE '^[A-Z_]+=' /srv/vault/current/.env.server.example | sort -u) \
     <(grep -oE '^[A-Z_]+=' /srv/vault/.env.server | sort -u)
```

Lines marked `<` are in the example and not on this machine. Most are optional
(the code carries the same default), but read the pull request that added them
before assuming so.

### The settings worth knowing by name

| Key | What it controls |
|---|---|
| `DATABASE_URL`, `POSTGRES_*` | the database connection. The password is written twice and the two must match |
| `GENERATION_BACKEND` | who writes answers. `claude` (the CLI, off machine) or `ollama` (here, slow) |
| `CLAUDE_COMMAND` | the absolute path of the pinned Claude CLI |
| `AUTH_ENFORCE` | whether the answering endpoints require a signed-in person. Must be `1` here |
| `AUTH_ALLOWED_EMAIL_DOMAINS` | which email domains may create an account |
| `CLICKUP_SOURCE` | `gateway` (the read-only mirror, the default) or `clickup` (ClickUp's own API) |
| `VAULT_GATEWAY_URL`, `VAULT_GATEWAY_KEY` | how to reach the mirror. A gateway key against ClickUp's own API fails with 401 on every poll |
| `CLICKUP_SYNC_ENABLED`, `CLICKUP_POLL_INTERVAL_SECONDS` | the ClickUp poll and how often |
| `CLICKUP_BLOCKED_SPACE_IDS`, `CLICKUP_BLOCKED_LIST_NAMES` | what is never read. HR, time off, billing, and every client Admin list |
| `CLICKUP_ALLOWED_LIST_IDS` | leave empty. A full ingest with this set prunes everything outside it |
| `CLICKUP_MAX_REMOVALS_PER_POLL` | a ceiling that makes one poll unable to empty the index. `0` means no ceiling |
| `REFRESH_ENABLED`, `REFRESH_DAYS`, `TZ` | the weekend corpus refresh and its window |
| `SANITIZER_*`, `HF_HOME`, `HF_HUB_OFFLINE` | the redaction gate in front of anything leaving the machine, and its offline model cache |
| `LOG_LEVEL`, `LOG_DIR` | how much is logged and where the file logs go |
| `METRICS_*` | the Prometheus listener on `127.0.0.1:9101` |

---

## 11. The database

### Opening a session

```bash
PGU=$(sed -n 's/^POSTGRES_USER=//p' /srv/vault/.env.server | head -1)
PGD=$(sed -n 's/^POSTGRES_DB=//p' /srv/vault/.env.server | head -1)

docker exec -it vault-postgres psql -U "$PGU" -d "$PGD"
```

`psql` is PostgreSQL's terminal. Inside it: `\dt` lists tables, `\d table`
describes one, `\q` quits. Every statement ends with a semicolon. Reading this
way is safe; the risk is only in what you type.

### The queries worth having

```bash
docker exec -i vault-postgres psql -U "$PGU" -d "$PGD" <<'SQL'
-- how much of each thing is indexed
select collection, count(*) from document_chunks group by 1 order by 1;
select collection, count(*) from internal_document_chunks group by 1 order by 1;
select collection, count(*) from task_comments group by 1 order by 1;

-- what the freshness inventory knows, per source
select origin, collection, status, count(*) from ingested_documents
 group by 1,2,3 order by 1,2,3;

-- documents that keep failing to refresh
select source_path, consecutive_failures, last_indexed from ingested_documents
 where consecutive_failures > 0 order by consecutive_failures desc limit 20;

-- people and sessions
select count(*) from users;
select count(*) from user_sessions where revoked_at is null;

-- database size on disk
select pg_size_pretty(pg_database_size(current_database()));
SQL
```

### Accounts

A backend command run by hand needs the same environment the service gets:
the database URL, the secrets, and the import path. `systemd-run` is the
supported way to borrow it, because it reads the same environment file
systemd hands the service. `--pty` gives the command a terminal, which a
password prompt needs.

```bash
sudo systemd-run --quiet --wait --pty --collect --uid=vault --gid=vault \
  --working-directory=/srv/vault/current/backend \
  --property=EnvironmentFile=/srv/vault/.env.server \
  --setenv=PYTHONPATH=/srv/vault/current/backend/src \
  /srv/vault/current/backend/.venv/bin/python -m auth.reset_password someone@example.com
```

It asks for the new password twice, never takes it on the command line, clears
the lockout, and ends every session that account had open.

There is no email on this deployment, so there is no self-service reset. An
administrator running that command is the recovery path, which is why the
sign-in page says to ask one.

The same wrapper runs any other backend command with the service's settings,
for example the Slack service token
(`-m auth.service_token issue --token-file ... --digest-file ...`) or the
schema check (`-m src.db.migrate`). Swap `--pty` for `--pipe` when the command
needs no terminal.

### Backing up

```bash
bash /srv/vault/current/ops/backup.sh
ls -lh /srv/vault/shared/backups/ | tail -3
```

It dumps through the container so the tool matches the server version, checks
the archive can be read, restores it into a throwaway database, queries that,
drops it, and only then keeps the file. A dump that fails any of those is
deleted rather than kept as a false comfort. Fourteen days are retained.

**Both backups and database live on the same machine.** An off-machine copy
does not exist yet. Copy a dump to another host before anything risky:

```bash
# from your own machine
scp vault@100.81.101.92:/srv/vault/shared/backups/vault-<time>.dump .
```

Restoring is a heavier decision than a rollback and is written up in
[vm-integration-testing.md](vm-integration-testing.md). Stop every writer
first: the ingest (section 8), then `sudo systemctl stop vault-api`.

---

## 12. The `ops/` folder

`ops/` is the operations toolbox. It is part of the repository, so the copy
you should run is inside the live release, at `/srv/vault/current/ops/`, with
the exception noted for `deploy.sh`.

| File | What it is | How it is used here |
|---|---|---|
| `deploy.sh` | The deployment driver: build a release, swap the symlink, restart, health check, roll back on failure | `bash /srv/vault/repo/ops/deploy.sh` with a sha, or `--rollback`. Run the copy in `repo`, not the one in the release |
| `bootstrap.sh` | One-time machine layout: creates `/srv/vault/{releases,shared,...}`, the first `.env.server`, installs the API unit. Idempotent | Run once at setup, and again only when a release adds a shared directory; its pull request will say so |
| `vault-api.service` | The API's systemd unit: user, environment file, memory ceiling, sandboxing, the two startup checks | Installed into `/etc/systemd/system/` by every deployment. Read it to see what the service is allowed to touch |
| `vault-slack.service` | The Slack app's unit, stricter: no home directory, no writable path | Installed the same way, only if Slack is set up |
| `backup.sh` | The verified nightly database dump | `bash /srv/vault/current/ops/backup.sh`, or by `vault-backup.timer` |
| `health-monitor.sh` | Reads `/api/health` and alerts when the verdict changes. Catches the expired Claude login that no process metric sees | Run by `vault-health.timer` every five minutes |
| `clickup_ingest.sh` | The full ClickUp ingest in tmux, with resume, progress bar and a checkpoint | Section 8 |
| `check_forge_gateway.py` | Read-only check that the gateway answers and the key is accepted. Prints no credentials | `python3 /srv/vault/repo/ops/check_forge_gateway.py --env-file /srv/vault/.env.server`. Expect two HTTP 200s and `PASS` |
| `ci_deploy.py` | Runs on the GitHub runner: joins the tailnet, asks the VM to deploy a tested commit, reports the result | Not run by hand |
| `ci-deploy-remote.sh` | What the runner executes on the VM. It refuses unless the checkout is clean, on `main`, and every tool is present | Not run by hand. Its refusals explain most "CI did not deploy" puzzles |
| `validate_units.py` | Checks the unit files parse, on a machine without `/srv/vault` | CI |
| `validate_forge_setup.py` | Offline check of the gateway configuration, no credential needed | CI, and useful after editing compose or the environment file |
| `validate_dashboard.py` | Checks the Grafana dashboard asks for metrics the code still exports | CI. A renamed metric otherwise shows as an empty panel, which looks like an idle system |
| `observability/` | Node Exporter, Prometheus and Grafana: `SETUP.md`, `README.md`, `INTERN-GUIDE.md`, the unit file, the dashboards | Section 14 |
| `tests/` | Tests for the deployment scripts themselves | CI |

---

## 13. Troubleshooting

| Symptom | First command | Usual cause and fix |
|---|---|---|
| The website does not load | `systemctl is-active vault-api` | The API is down. `sudo journalctl -u vault-api -n 80`, then `sudo systemctl restart vault-api` |
| The page loads, every question fails | `curl -s localhost:8000/api/health \| grep generation` | The Claude login expired. As `vault`, run the CLI named in `CLAUDE_COMMAND` and sign in again, then restart the API |
| `"status": "degraded"` | `sudo journalctl -u vault-api -n 80 --no-pager` | Generation unreachable, or the graph failed to build at startup |
| Answers are very slow | `docker stats --no-stream` and `/srv/vault/current/ops/clickup_ingest.sh status` | An ingest is embedding on the same CPU. Expected while it runs; stop it if it must be fast now |
| New ClickUp material is not arriving | `curl -s localhost:8000/api/health \| grep clickup_sync` | `enabled-but-stopped` means the loop died: read the journal. `disabled` means the setting is off |
| A poll logs "refusing to remove ... past the ceiling" | `grep -n '^CLICKUP_ALLOWED_LIST_IDS=\|^CLICKUP_MAX_REMOVALS' /srv/vault/.env.server` | The tripwire did its job. Check the scope settings before raising the ceiling |
| The service restarts in a loop | `systemctl status vault-api` then the journal | A startup check fails: the database is not up, or the sanitizer weights are missing from `HF_HOME` |
| The disk is filling up | `df -h /` and `du -sh /srv/vault/releases/* /srv/vault/shared/backups` | Old releases are pruned to three automatically; backups to 14 days. A stuck deployment can leave a half-built release |
| Everything looks fine but nobody can reach it | `sudo tailscale status` and `sudo tailscale serve status` | The tailnet or the HTTPS mapping dropped. `sudo tailscale serve --bg 8000` restores the mapping |
| Cannot sign in, and no reset email | there is none, by design | an administrator resets the password with the `systemd-run` command in section 11 |

Whatever the symptom, these three commands cover most of the distance:

```bash
systemctl status vault-api
sudo journalctl -u vault-api -n 100 --no-pager
curl -s localhost:8000/api/health | python3 -m json.tool
```

---

## 14. Access and monitoring

```bash
sudo tailscale status              # is this machine on the tailnet, and who else is
sudo tailscale serve status        # the HTTPS mapping, and the address people use
ss -tlnp | grep -E '8000|5432|11434|9101'    # what is listening, and on which address
```

Everything listens on `127.0.0.1`, which means this machine only. Tailscale
Serve is the single door in, it gives a real HTTPS certificate, and it keeps
The Vault on the tailnet. `tailscale funnel`, which publishes to the open
internet, must never be used here.

If monitoring is installed:

```bash
systemctl is-active node-exporter                       # host metrics on 127.0.0.1:9100
curl -fsS http://127.0.0.1:9101/metrics | head          # the API's own metrics
vmon() { docker compose --env-file /srv/vault/.env.observability \
          -f /srv/vault/monitoring/compose.observability.yml "$@"; }
vmon ps                                                  # Prometheus and Grafana
```

Grafana is published to operators on tailnet port 8443. Installation and
operation are in [ops/observability/SETUP.md](../ops/observability/SETUP.md).
Monitoring sends no alerts; `vault-health.timer` is the alerting path.

---

## 15. Things never to do

- `docker compose ... down -v`, or `docker volume rm the-vault_postgres_data`.
  The `-v` deletes the database: corpus, vector index, accounts,
  conversations. Plain `down`, `stop` and `restart` are safe.
- `source /srv/vault/.env.server`. A value with a space in it becomes a
  command.
- `git reset --hard` or `git checkout -f` in `/srv/vault/repo` to force a pull
  through. Read what is there first: that checkout is the copy of `deploy.sh`
  that runs.
- Switching `/srv/vault/repo` to a feature branch. Test a branch in a separate
  worktree under your home directory instead
  (`git -C /srv/vault/repo worktree add --detach "$HOME/test" origin/<branch>`).
- A full ClickUp ingest with `CLICKUP_ALLOWED_LIST_IDS` set.
- `rm -rf` anything under `/srv/vault/shared/`. That directory is the part
  that deliberately survives deployments: the ingest checkpoint, the backups,
  the model cache, the logs, the Slack token.
- Deploying during the Friday or Saturday refresh window while
  `REFRESH_ENABLED=1`, unless you mean to interrupt the sweep.
- Editing files inside `/srv/vault/releases/<sha>/`. A release is immutable
  and the next deployment replaces it. Fix it in git and deploy.

---

## 16. Quick reference

```bash
# state
systemctl is-active vault-api vault-slack
docker ps --format 'table {{.Names}}\t{{.Status}}'
curl -s localhost:8000/api/health | python3 -m json.tool

# logs
sudo journalctl -u vault-api -f
sudo journalctl -u vault-api -p err --since today --no-pager

# restart after changing a setting
sudo systemctl restart vault-api

# deploy, verify, roll back
cd /srv/vault/repo && git pull --ff-only origin main && bash ops/deploy.sh
readlink -f /srv/vault/current
bash /srv/vault/repo/ops/deploy.sh --rollback

# the ClickUp ingest
/srv/vault/current/ops/clickup_ingest.sh status
/srv/vault/current/ops/clickup_ingest.sh start
/srv/vault/current/ops/clickup_ingest.sh stop

# backup now
bash /srv/vault/current/ops/backup.sh

# database
docker exec -it vault-postgres psql -U vault -d vault_db
```
