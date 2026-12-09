# Monitoring on the VM: setup and operation

How the monitoring stack runs on the Vault VM, how its Docker Compose file
works, how to install Prometheus, Grafana and Node Exporter, and how to use
them day to day.

For an existing, working Vault VM (Proxmox LXC guest, Debian 13, 12 GB RAM,
4 cores, x86-64). A fresh VM first needs the
[base installation](../../docs/vm-mvp-deployment-plan.md). For the concepts
and every line of the code, read the [intern guide](INTERN-GUIDE.md); for the
file map, the [README](README.md).

---

## 1. What runs where

```
 operator laptop on the tailnet
        |
        |  https://<vm>.<tailnet>.ts.net:8443      Tailscale Serve, operators only
        v
 +------------------------------ Vault VM, one Linux host ------------------------------+
 |                                                                                      |
 |   Grafana        127.0.0.1:3000   container, host network    draws the dashboard     |
 |      |  PromQL over HTTP                                                             |
 |      v                                                                               |
 |   Prometheus     127.0.0.1:9090   container, host network    stores 7 days           |
 |      |  scrapes every 30 s                                                           |
 |      +-------------------------------+                                               |
 |      v                               v                                               |
 |   API metrics  127.0.0.1:9101      Node Exporter  127.0.0.1:9100                     |
 |   a thread inside the uvicorn      systemd unit node-exporter                        |
 |   process of systemd unit          CPU, memory, filesystems only                     |
 |   vault-api                                                                          |
 |                                                                                      |
 |   Unchanged and not scraped: the-vault Compose project (PostgreSQL, Ollama)          |
 +--------------------------------------------------------------------------------------+
```

| Piece | Runs as | Listens on | Managed by | Keeps data in |
|---|---|---|---|---|
| API metrics listener | thread in the API process | 127.0.0.1:9101 | `vault-api.service`, deployed by CI | nothing (counters reset when the API restarts) |
| Node Exporter 1.12.1 | host binary, user `node-exporter` | 127.0.0.1:9100 | `node-exporter.service` | nothing |
| Prometheus 3.14.0 | container, uid 65534 | 127.0.0.1:9090 | Compose project `vault-observability` | `/srv/vault/shared/observability/prometheus` |
| Grafana 13.2.2 | container, uid 472 | 127.0.0.1:3000 | Compose project `vault-observability` | `/srv/vault/shared/observability/grafana` |

Everything listens on loopback. The only way in from outside the VM is the
Tailscale Serve mapping to Grafana on port 8443. Prometheus is reached through
an SSH tunnel or from the VM itself, and the metrics ports are never published.

Prometheus pulls; nothing pushes. Every 30 seconds it fetches the text page at
each target's `/metrics`, and records `up = 1` if the fetch worked and `up = 0`
if it did not. That `up` series is the scrape-health panel.

---

## 2. How the Compose file works on the VM

The file is [compose.observability.yml](../../compose.observability.yml) at the
repository root. It defines two services, `prometheus` and `grafana`, and
nothing else.

### 2.1 A separate Compose project, outside the release

`name: vault-observability` makes it its own Compose project, separate from the
application's `the-vault` project (`compose.server.yml`: PostgreSQL, Ollama and
the model-pull job). The two never share a network, a volume or a lifecycle.

It also lives in a different place. The application runs from
`/srv/vault/current`, a symlink that CI moves to a new release directory on
every merge to `main`. The monitoring stack runs from `/srv/vault/monitoring`,
a copy exported once with `git archive` from a chosen release. So:

- a deploy, a rollback or a failed deploy never restarts or reconfigures
  Prometheus or Grafana, and history is not interrupted;
- a change to the monitoring files in a later merge does **nothing** on the VM
  until someone re-exports and recreates (section 5).

### 2.2 Host networking, and why

Both services use `network_mode: host`, which means the container shares the
VM's network stack instead of getting its own.

The reason is that both scrape targets bind `127.0.0.1` on the host. Inside a
normally networked container, `127.0.0.1` is the container itself, so
Prometheus could not reach `127.0.0.1:9101` without either publishing the
metrics port more widely or adding a `host.docker.internal` route (and that
route cannot reach a service bound only to the host's loopback). With host
networking, the addresses in [prometheus.yml](prometheus.yml)
(`127.0.0.1:9101`, `127.0.0.1:9100`) mean exactly what they say.

Consequences worth knowing:

- There is no `ports:` section. Each service is told where to listen:
  Prometheus by `--web.listen-address=127.0.0.1:9090`, Grafana by
  `GF_SERVER_HTTP_ADDR=127.0.0.1` and `GF_SERVER_HTTP_PORT=3000`. Drop either
  setting and the service would listen on every interface of the VM.
- Grafana finds Prometheus at `http://127.0.0.1:9090` (the provisioned
  datasource) for the same reason.
- The file is Linux-only. Host networking behaves differently on Docker Desktop;
  for a local run see section 5.4 of the [intern guide](INTERN-GUIDE.md).

### 2.3 Where each mounted file comes from

Relative paths in a Compose file resolve against the directory of the Compose
file, so `./ops/observability/...` means `/srv/vault/monitoring/ops/observability/...`,
whatever directory you run `docker compose` from.

| Mounted into the container | From the VM | Mode | Purpose |
|---|---|---|---|
| `/etc/prometheus/prometheus.yml` | `/srv/vault/monitoring/ops/observability/prometheus.yml` | read-only | the two scrape jobs |
| `/prometheus` | `/srv/vault/shared/observability/prometheus` | read-write | the time-series database |
| `/etc/grafana/provisioning/datasources` | `.../grafana/provisioning/datasources` | read-only | the "Vault Prometheus" datasource |
| `/etc/grafana/provisioning/dashboards` | `.../grafana/provisioning/dashboards` | read-only | tells Grafana where dashboards live |
| `/var/lib/grafana/dashboards` | `.../grafana/dashboards` | read-only | the dashboard JSON |
| `/var/lib/grafana` | `/srv/vault/shared/observability/grafana` | read-write | Grafana's own database: accounts, sessions |
| `/run/secrets/grafana_admin_password` | the file named by `GRAFANA_ADMIN_PASSWORD_FILE` | read-only | first admin password |
| `/tmp` | tmpfs, 64 MB | read-write | Grafana scratch space |

The two data directories are absolute paths under `/srv/vault/shared`, next to
the application's other persistent state, so re-exporting the configuration
never touches history. The images run as fixed numeric users, which is why
setup creates those directories owned by `65534` (Prometheus runs as `nobody`)
and `472` (Grafana's user). Wrong ownership is the most common reason a
container restarts in a loop.

### 2.4 The env file and the password secret

The Compose file reads three variables, supplied by
`--env-file /srv/vault/.env.observability`:

| Variable | Used for | If missing |
|---|---|---|
| `GRAFANA_ROOT_URL` | `GF_SERVER_ROOT_URL`: the public HTTPS address Grafana builds links and redirects from | Compose refuses to start (`:?` in the file) |
| `GRAFANA_ADMIN_USER` | the first admin account's name | defaults to `vault-admin` |
| `GRAFANA_ADMIN_PASSWORD_FILE` | the host file holding the first admin password | Compose refuses to start |

This file is separate from `/srv/vault/.env.server`, which belongs to the API.
Forget `--env-file` and every Compose command fails with "required variable ...
is missing a value". That is the file doing its job.

The password travels as a Compose `secret`: the host file is mounted read-only
at `/run/secrets/grafana_admin_password` and Grafana reads it through
`GF_SECURITY_ADMIN_PASSWORD__FILE`, so the password is never an environment
variable visible in `docker inspect`. Grafana uses it **only when it creates a
new database**. Changing the file later does not change the login; section 6
has the reset.

### 2.5 Provisioning: the datasource and the dashboard

Nothing is clicked together in the Grafana UI. On start Grafana reads:

- [datasources/prometheus.yml](grafana/provisioning/datasources/prometheus.yml):
  one datasource named **Vault Prometheus**, uid `vault-prometheus`, pointing at
  `http://127.0.0.1:9090`, default, and not editable in the UI.
- [dashboards/vault.yml](grafana/provisioning/dashboards/vault.yml):
  a provider that loads every JSON file in `/var/lib/grafana/dashboards` into a
  folder called **Vault**, re-reads it every 30 seconds, and marks the result not
  editable.
- [vault-lightweight.json](grafana/dashboards/vault-lightweight.json):
  the one dashboard, **Vault lightweight monitoring**, 12 panels.

Because the dashboard is provisioned and not editable, a change made in the UI
cannot be saved over it. To experiment, use **Save as** to make a copy (it lives
only in Grafana's database). A permanent change goes into the JSON in the
repository, through a PR, where CI's `ops/validate_dashboard.py` checks that
every query names a metric the API really exports.

### 2.6 Hardening and limits

| Setting | Prometheus | Grafana | Effect |
|---|---|---|---|
| Image pinned by digest | yes | yes | the image cannot change under the same tag |
| `read_only: true` | yes | yes | only the mounted data directories (and Grafana's tmpfs) are writable |
| `cap_drop: [ALL]`, `no-new-privileges` | yes | yes | no Linux capabilities, no privilege escalation |
| `mem_limit` | 768 MiB | 384 MiB | the container is killed, not the VM, if it runs away |
| `cpus` | 0.75 | 0.5 | cannot starve the API of CPU |
| `pids_limit` | 128 | 128 | bounds runaway process creation |
| `restart: unless-stopped` | yes | yes | back after a crash or a reboot, unless someone stopped it |
| Log rotation | 10 MB x 3 | 10 MB x 3 | container logs cannot fill the disk |
| Retention | 7 days or 5 GB, whichever first | n/a | Prometheus prunes its own oldest data |

Grafana is also switched to a quiet, closed posture: no anonymous access, no
sign-up, no new organisations, secure cookies only, no update checks or usage
reporting, no plugin downloads, no Gravatar, no external snapshots, no news
feed, and **alerting disabled** (including any rules left in the database by an
earlier installation).

### 2.7 What each kind of change needs

| You changed | To apply it | Why |
|---|---|---|
| `prometheus.yml` | `vmon up -d --force-recreate prometheus` | the file is mounted by inode; a re-exported file is a new inode the running container cannot see, and Prometheus here has no reload endpoint |
| the dashboard JSON | nothing, wait up to 30 s | the dashboards directory is mounted as a directory and the provider re-reads it |
| the datasource or provider YAML | `vmon restart grafana` | provisioning is read at start |
| `compose.observability.yml` or `.env.observability` | `vmon up -d` | Compose recreates only the services whose configuration changed |
| `METRICS_*` in `.env.server` | `sudo systemctl restart vault-api` | the API reads them once, at start |

(`vmon` is the shortcut defined in section 3.8.)

### 2.8 Memory on a 12 GB VM

The memory allocation across the VM is one joint budget. These are the
ceilings configured today, not measured usage:

| Piece | Ceiling | Set in |
|---|---|---|
| Ollama (embeddings) | 5 GiB | `compose.server.yml` |
| PostgreSQL | 1.5 GiB | `compose.server.yml` |
| API, including its Claude CLI children and the sanitizer model | 2500 MiB | `vault-api.service` `MemoryMax` |
| Slack bot | 400 MiB | `vault-slack.service` |
| Prometheus | 768 MiB | `compose.observability.yml` |
| Grafana | 384 MiB | `compose.observability.yml` |
| Node Exporter | 128 MiB | `node-exporter.service` |
| **Total of ceilings** | **about 10.6 GiB** | leaves about 1.4 GiB for the kernel, Docker, tailscaled and PostgreSQL's page cache |

Monitoring adds about 1.25 GiB of ceilings. With a few hundred series its real
use should be well below that, but that is an estimate: check
`docker stats --no-stream $(vmon ps -q)` after a day and record the numbers.

---

## 3. First-time setup

### Before you start

- Run the commands as `vault` in one SSH session, one block at a time, using
  `sudo` where shown. Do **not** paste `set -euo pipefail` into the session: in
  an interactive shell `set -e` logs you out the moment any command fails, a
  failed check included, and takes shell variables such as `release_sha` with
  it.
- You need `jq`, `curl` and `openssl` on the VM; outbound HTTPS to GitHub and
  Docker Hub; and rights to edit the tailnet policy (or someone who has them)
  for the 8443 grant in step 3.10.
- The API half ships through the ordinary route: merge to `main`, CI passes,
  and the `deploy` job puts that commit on the VM. There is no monitoring
  branch and no deployment variable. See
  [continuous deployment](../../docs/continuous-deployment.md). The rest of
  this section is installed separately and on its own schedule.

```bash
ssh vault@vault
```

### 3.1 Confirm the running release has the metrics listener

```bash
release_sha=$(basename "$(readlink -f /srv/vault/current)")
echo "$release_sha"
grep -q METRICS_PORT /srv/vault/current/backend/src/config.py \
  && echo "metrics listener present" \
  || echo "not in this release yet: wait for the CI deploy"
curl -fsS http://127.0.0.1:9101/metrics | grep '^vault_answers_total'
```

The last command should print three lines, one per outcome (`success`, `error`,
`cancelled`), all zero on a quiet API. If the listener is missing, stop here:
do not switch the checkout by hand, wait for the deploy. If the release has it
but nothing answers on 9101, check the journal (section 6): the API starts
without metrics, and says so, when it cannot bind the port.

### 3.2 Back up and check headroom

```bash
bash /srv/vault/current/ops/backup.sh
free -h
df -h /srv/vault/shared
```

Allow about 1.25 GiB of memory (section 2.8) and at least 10 GiB of free disk,
including Prometheus's write-ahead log, compaction and backups.

### 3.3 Export the monitoring configuration

Upgrading from the earlier, larger monitoring setup only: stop its Grafana
first, so its alert rules stop evaluating before the metrics they read go away.

```bash
if [ -f /srv/vault/monitoring/compose.observability.yml ]; then
  docker compose --env-file /srv/vault/.env.observability \
    -f /srv/vault/monitoring/compose.observability.yml stop grafana
fi
```

Move any previous copy aside (never delete it), then export a clean one from
the running release and note where it came from:

```bash
if [ -d /srv/vault/monitoring ]; then
  mv /srv/vault/monitoring "/srv/vault/monitoring.backup-$(date -u +%Y%m%dT%H%M%S)"
fi
sudo install -d -o vault -g vault -m 0755 /srv/vault/monitoring
git -C /srv/vault/repo archive "$release_sha" compose.observability.yml ops/observability \
  | tar -x -C /srv/vault/monitoring
echo "$release_sha" > /srv/vault/monitoring/EXPORTED_FROM
ls /srv/vault/monitoring/ops/observability
```

Exporting from the running release keeps the dashboard in step with the code
that produces its metrics, and a clean export means no old alert or dashboard
file survives by accident. Persistent data lives elsewhere
(`/srv/vault/shared/observability`), so this never touches history.

### 3.4 API settings

The listener is on by default, on `127.0.0.1:9101`. Writing the settings out
makes that explicit:

```bash
sudo cp -p /srv/vault/.env.server "/srv/vault/.env.server.backup-$(date -u +%Y%m%dT%H%M%S)"
sudoedit /srv/vault/.env.server
```

Set each key once, and leave everything else in the file as it is:

```dotenv
METRICS_ENABLED=true
METRICS_HOST=127.0.0.1
METRICS_PORT=9101
```

`METRICS_HOST` must be a literal loopback address: `localhost` is refused and
so is any LAN or tailnet address, and the API will not start with it. Remove
leftovers from the earlier setup if present: `METRICS_STATE_PATH`,
`METRICS_READINESS_INTERVAL_SECONDS`, `METRICS_REFRESH_EXPECTED_INTERVAL_SECONDS`,
`METRICS_INGESTION_GRACE_SECONDS`. Old freshness SQLite files can stay; nothing
reads them.

If you changed anything, restart the API at a quiet moment (in-flight answers
are cut off) and confirm it is healthy:

```bash
sudo systemctl restart vault-api
curl -fsS http://127.0.0.1:8000/api/health | jq '{status, generation, graph_ready}'
```

Keep the API at one worker (`--workers 1` in the unit). Each worker would have
its own counters, and a second one could not bind port 9101.

### 3.5 Data directories and the Grafana password

```bash
sudo install -d -o vault -g vault -m 0755 /srv/vault/shared/observability
sudo install -d -o 65534 -g 65534 -m 0750 /srv/vault/shared/observability/prometheus
sudo install -d -o 472 -g 0 -m 0750 /srv/vault/shared/observability/grafana
sudo install -d -m 0700 /srv/vault/secrets
if ! sudo test -f /srv/vault/secrets/grafana-admin-password; then
  sudo sh -c 'umask 077; openssl rand -hex 32 > /srv/vault/secrets/grafana-admin-password'
fi
sudo test -s /srv/vault/secrets/grafana-admin-password && echo "password file ok"
sudo chown 472:0 /srv/vault/secrets/grafana-admin-password
sudo chmod 0400 /srv/vault/secrets/grafana-admin-password
```

These commands keep existing data and an existing password. If an earlier
setup used a different password-file path, keep that path and put it in the
env file in the next step.

### 3.6 The monitoring env file

```bash
if [ -f /srv/vault/.env.observability ]; then
  sudo cp -p /srv/vault/.env.observability "/srv/vault/.env.observability.backup-$(date -u +%Y%m%dT%H%M%S)"
else
  sudo install -o vault -g vault -m 0600 \
    /srv/vault/monitoring/ops/observability/observability.env.example \
    /srv/vault/.env.observability
fi
sudo tailscale status --json | jq -r '.Self.DNSName | rtrimstr(".")'
sudoedit /srv/vault/.env.observability
```

Use the DNS name printed above:

```dotenv
GRAFANA_ROOT_URL=https://vault.YOUR-TAILNET.ts.net:8443/
GRAFANA_ADMIN_USER=vault-admin
GRAFANA_ADMIN_PASSWORD_FILE=/srv/vault/secrets/grafana-admin-password
```

The root URL must match the address you will open exactly, including `:8443`
and the trailing slash, or sign-in redirects go to the wrong place. Remove
`GRAFANA_CONTACT_POINTS_FILE` if an earlier setup left it; nothing reads it, and
the old receiver file can stay in `/srv/vault/secrets` unmounted.

### 3.7 Install Node Exporter

```bash
sudo bash /srv/vault/monitoring/ops/observability/install-node-exporter.sh
systemctl is-active node-exporter
curl -fsS http://127.0.0.1:9100/metrics | grep '^node_memory_MemTotal_bytes'
```

The script downloads the pinned 1.12.1 release from GitHub, verifies its
SHA-256 checksum, creates an unprivileged `node-exporter` user, and installs and
enables the systemd unit. Only the CPU, memory and filesystem collectors are
on. It is safe to re-run.

### 3.8 Validate and start Prometheus and Grafana

Define a shortcut once per shell (or append the line to `~/.bashrc`):

```bash
vmon() { docker compose --env-file /srv/vault/.env.observability -f /srv/vault/monitoring/compose.observability.yml "$@"; }
```

Then:

```bash
vmon config --quiet && echo "compose file ok"
vmon pull
vmon run --rm --no-deps --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
vmon up -d --force-recreate
vmon ps
```

`--force-recreate` guarantees the containers see the freshly exported files
(section 2.7). If Compose warns about orphan containers, they are services from
an earlier setup: look at them with `docker ps`, and only then remove them with
`vmon up -d --remove-orphans`.

On an upgrade from the earlier setup: the dashboard provider removes that
setup's obsolete provisioned dashboards and leaves **Vault lightweight
monitoring**; alert metadata already in Grafana's database is kept but never
evaluated, because alerting is disabled, so do not re-enable it without a
review; old Prometheus series expire on their own within 7 days. Choose a time
range after the rollout when reading the answer panels, because older series
carried different labels.

### 3.9 Check that Prometheus is collecting

Wait about a minute (startup plus two 30-second scrapes), then:

```bash
curl -fsS http://127.0.0.1:9090/-/ready
curl -fsS http://127.0.0.1:3000/api/health | jq '{database, version}'
curl -fsS http://127.0.0.1:9090/api/v1/targets \
  | jq '.data.activeTargets[] | {job: .labels.job, health, lastError}'
```

Expect exactly two targets, `vault` and `node`, both `"health": "up"` with an
empty `lastError`. If you are on a Proxmox LXC guest, do the checks in
[README.md, Proxmox LXC validation](README.md#proxmox-lxc-validation) before
quoting any VM CPU, RAM or disk number: a container guest can report the
physical host's figures.

### 3.10 Publish Grafana on the tailnet

Look at the existing Serve mappings first. The application's mapping on 443
must stay; add it only if it is missing:

```bash
sudo tailscale serve status
# Only if the application mapping is absent:
sudo tailscale serve --bg --https=443 http://127.0.0.1:8000
```

Then add Grafana on 8443:

```bash
sudo tailscale serve --bg --https=8443 http://127.0.0.1:3000
sudo tailscale serve status
```

Restrict port 8443 to operators in the tailnet policy. A grant along these
lines, with your own group name and the VM's actual tag:

```json
{ "src": ["group:vault-operators"], "dst": ["tag:<the VM's tag>"], "ip": ["tcp:8443"] }
```

Check that no broader grant (for example one allowing all ports to all members)
also opens 8443. Never use `tailscale funnel` (public internet) or
`tailscale serve reset` (it removes the application's mapping too).

### 3.11 First sign-in

Open the `GRAFANA_ROOT_URL` from a laptop on the tailnet. Sign in as
`vault-admin` with the password from:

```bash
sudo cat /srv/vault/secrets/grafana-admin-password
```

An existing Grafana database keeps the login it already had. Always use the
HTTPS address: secure cookies are on, so a plain-HTTP route (for example an SSH
tunnel to port 3000) will not keep you signed in.

Sign-up is disabled, so give each other person their own account under
**Administration > Users and access > Users** with the Viewer role, rather than
sharing the admin password. Same reasoning as the application's per-person
accounts: one leaver can be removed without rotating everyone.

---

## 4. Using it

### 4.1 The dashboard

**Dashboards > Vault > Vault lightweight monitoring.** Opens on the last 15
minutes, refreshing every 30 seconds.

| Panel | What it shows | How to read it |
|---|---|---|
| Scrape health | `up` for `vault` and `node` | Both at 1. A drop to 0 means Prometheus could not fetch that target, not that users are affected |
| Answers in the last 15 minutes | answers by outcome: `success`, `error`, `cancelled` | `cancelled` is a user closing the tab or leaving mid-answer |
| Answer rate | answers per second, 5-minute window | tiny numbers are normal for a handful of users |
| Answer failure percentage | errors / (successes + errors) | the headline reliability number; cancellations are excluded |
| Average answer duration by route | mean of successful answers, one line per route | one very slow answer pulls it up |
| p95 answer duration by route | 95th percentile of successful answers, one line per route | compare `internal` with the 15 s dashed line and `deep_search` with the 40 s one (the PRD targets); `local` has no target |
| p95 stage duration | 95th percentile per pipeline stage | the tallest line is where the time goes |
| Stage failure percentage | errors and timeouts / all, per stage | which stage fails, not only that an answer did; a stage cancelled because the person left does not count |
| API process memory | resident memory of the uvicorn process | see 4.2 |
| VM CPU used | 100 minus idle, averaged over visible cores | on an LXC guest, validate first (3.9) |
| VM RAM used | 1 minus available / total | same |
| VM disk used | per real filesystem | container layers and RAM filesystems are excluded |

The routes: `internal` (answered from The Vault's own sources), `deep_search`
(the evaluator found something missing and the web was searched), `local` (the
`/clickup`, `/comments`, `/notion` and `/attachment` commands) and `unknown`
(the answer ended before its route was decided; errors and cancellations,
mostly, which the duration panels leave out anyway).

The six stages: `retrieval` (the whole hybrid search), `embedding` (the
question's embedding, part of retrieval), `claude_queue` (time waiting for the
generation slot), `claude_call` (the generation itself), `external_search` (the
web fallback) and `parse_document` (reading a file: an upload, an attachment,
review intake, or the ClickUp poll's fallback parser). A rising `claude_queue`
means users are waiting in line, not that the model got slower; that is the
signal for the concurrency target.

Stage times are sums of effort, not a timeline: several Claude calls run
concurrently, so `claude_call` can exceed the answer's own duration. For one
specific slow answer, the `VaultTiming` lines in the API journal, found by trace
id, are still the place to look:

```bash
sudo journalctl -u vault-api --since '30 minutes ago' --no-pager | grep VaultTiming
```

### 4.2 Reading the numbers honestly

- **Low traffic makes the panels gappy.** Rates and percentiles use 5-minute
  windows. With a few answers an hour, lines appear and vanish, and a p95 from
  five answers is not a benchmark. For a fair picture use a longer window in
  Explore (4.3).
- **Percentiles are estimates between bucket edges.** The answer buckets are
  0.1, 0.5, 1, 2, 5, 10, 15, 30, 40, 60, 120, 300 and 600 seconds. There are
  edges at both targets, so "what share of internal answers finished within
  15 s" is an exact count (4.3), while a p95 shown as 22 s means "between 15
  and 30, estimated".
- **Time to first token is not measured.** The PRD's 3 s target for it has no
  panel.
- **`parse_document` is not only user requests.** It also counts the ClickUp
  poll's background fallback parser.
- **API process memory is the parent process only.** Claude CLI subprocesses
  share the unit's 2500 MiB `MemoryMax` but are not in this number, so the
  panel understates how close the API is to its limit. For the whole unit:
  `systemctl status vault-api | grep Memory`.
- **Counters reset when the API restarts**, so every deploy restarts them.
  `rate()` and `increase()` handle that; raw counter values do not mean much.

### 4.3 Asking your own questions

The easiest place is Grafana's **Explore**, with the **Vault Prometheus**
datasource. For the Prometheus UI itself, open a tunnel from your laptop
(PowerShell works too) and browse to http://127.0.0.1:19090:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:19090:127.0.0.1:9090 vault@vault
```

If SSH forwarding is refused, query from the VM instead; never publish 9090:

```bash
curl -fsS --get http://127.0.0.1:9090/api/v1/query --data-urlencode 'query=up' | jq .data.result
```

Queries that work at low traffic. Retention is 7 days, so `[7d]` is the longest
useful window.

| Question | PromQL |
|---|---|
| Answers per outcome, last 24 h | `sum by (outcome) (increase(vault_answers_total[24h]))` |
| Successful answers per route, last 24 h | `sum by (path) (increase(vault_answer_duration_seconds_count{outcome="success"}[24h]))` |
| p95 per route, last 24 h | `histogram_quantile(0.95, sum by (path, le) (increase(vault_answer_duration_seconds_bucket{outcome="success"}[24h])))` |
| Share of internal answers within 15 s, last 7 days | `sum(increase(vault_answer_duration_seconds_bucket{outcome="success",path="internal",le="15"}[7d])) / sum(increase(vault_answer_duration_seconds_count{outcome="success",path="internal"}[7d]))` |
| Share of deep-search answers within 40 s, last 7 days | the same with `path="deep_search",le="40"` |
| p95 per stage, last 24 h | `histogram_quantile(0.95, sum by (stage, le) (increase(vault_stage_duration_seconds_bucket[24h])))` |
| Share of Claude calls that queued over 5 s | `1 - sum(increase(vault_stage_duration_seconds_bucket{stage="claude_queue",le="5"}[24h])) / sum(increase(vault_stage_duration_seconds_count{stage="claude_queue"}[24h]))` |
| Peak API memory, last 24 h | `max_over_time(process_resident_memory_bytes{job="vault"}[24h])` |
| API restarts, last 24 h | `changes(process_start_time_seconds{job="vault"}[24h])` |
| Minutes a target was down, last 24 h | `sum_over_time((1 - up)[24h:30s]) / 2` |

A share of at least 0.95 means that route met its p95 target over the window.

No metric carries a question, an answer, a document, a user or a trace id, by
design and by test, so nothing here can identify who asked what.

### 4.4 Day-to-day Docker commands

| Task | Command |
|---|---|
| Status | `vmon ps` |
| Logs | `vmon logs --tail=100 grafana` or `prometheus`; add `-f` to follow |
| Restart one service | `vmon restart grafana` |
| Apply a changed `prometheus.yml` | `vmon up -d --force-recreate prometheus` |
| Stop, keeping data | `vmon stop` (start again with `vmon up -d`) |
| Remove containers, keeping data | `vmon down` |
| Container resource use | `docker stats --no-stream $(vmon ps -q)` |
| Disk used by monitoring | `sudo du -sh /srv/vault/shared/observability/*` |
| Everything after a reboot | `systemctl is-active docker vault-api node-exporter` and `vmon ps` |
| Listening ports | `ss -lnt \| grep -E ':(3000\|9090\|9100\|9101)\b'` |

The containers come back after a reboot on their own (`restart:
unless-stopped`) unless someone ran `vmon stop`. Data survives `down`, `up`
and reboots, because it lives in `/srv/vault/shared/observability`.

---

## 5. After a later merge to main

A merge deploys the API automatically and needs nothing here. The monitoring
files do **not** follow it (section 2.1). If the merge touched them, repeat the
export:

```bash
release_sha=$(basename "$(readlink -f /srv/vault/current)")
git -C /srv/vault/repo diff --stat "$(cat /srv/vault/monitoring/EXPORTED_FROM)" "$release_sha" \
  -- compose.observability.yml ops/observability
```

If that lists changes, redo steps 3.3 (skip the "earlier setup" block) and 3.8.
Image upgrades work the same way: the digest changes in
`compose.observability.yml` through a PR, then re-export and `vmon up -d`.

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `vault` target down, `connection refused` | API stopped, release predates the metrics listener, `METRICS_ENABLED=false`, or the listener could not bind | `systemctl status vault-api`; step 3.1; step 3.4; the row below |
| Journal says `Metrics listener could not bind 127.0.0.1:9101` | something else holds port 9101. The API keeps answering, without metrics | `sudo ss -lntp \| grep 9101`; stop that process and `sudo systemctl restart vault-api`, or change `METRICS_PORT` and the `vault` target in `prometheus.yml` together |
| `vault-api` fails with `METRICS_HOST must be a literal loopback address` | `localhost` or a non-loopback address in `.env.server` | set `METRICS_HOST=127.0.0.1` |
| `node` target down | Node Exporter not running | `systemctl status node-exporter`; re-run step 3.7 |
| Compose: `required variable ... is missing a value` | `--env-file` not passed, or the variable is empty | use `vmon`; check `/srv/vault/.env.observability` |
| Prometheus restarting, `permission denied` under `/prometheus` | data directory not owned by 65534 | `sudo chown -R 65534:65534 /srv/vault/shared/observability/prometheus` |
| Grafana restarting, `permission denied` | data directory or password file not owned by 472 | re-run step 3.5 |
| Grafana sign-in loops or redirects elsewhere | opened over HTTP, or `GRAFANA_ROOT_URL` differs from the address used | use the exact HTTPS URL; fix the env file; `vmon up -d` |
| Password rejected after changing the password file | the file only seeds a new database | reset in place (below) |
| Dashboard or folder missing | provisioning files not where the mounts expect | `vmon logs grafana \| grep -i provision`; check `/srv/vault/monitoring/ops/observability/grafana` |
| Panels say "No data" | nothing happened in the time range, or a target is down | widen the range; check Scrape health; ask a question in The Vault |
| Some route or stage lines missing | that route or stage did not run in the window | expected; `deep_search` and `external_search` appear only when the web fallback runs |

Reset the admin password to the contents of the password file, without putting
it in shell history:

```bash
sudo cat /srv/vault/secrets/grafana-admin-password \
  | vmon exec -T grafana grafana cli admin reset-admin-password --password-from-stdin
```

Diagnostics in one go:

```bash
sudo journalctl -u vault-api -u node-exporter --since '15 minutes ago' --no-pager
vmon logs --tail=100
ss -lnt | grep -E ':(3000|9090|9100|9101)\b'
```

---

## 7. Rollback and removal

**Application rollback** (`bash /srv/vault/repo/ops/deploy.sh --rollback`) does
not touch monitoring, and does not undo database migrations. An older release
may export fewer metrics, and its panels go empty until you roll forward.

**Monitoring configuration rollback:** stop the stack, move the current
`/srv/vault/monitoring` aside, move a `monitoring.backup-*` copy back, and
`vmon up -d --force-recreate`. If that copy came from the earlier setup, review
its alert configuration before starting its Grafana.

**Removing monitoring** without touching answers:

```bash
vmon down
sudo systemctl disable --now node-exporter
sudo tailscale serve --https=8443 off
```

Then set `METRICS_ENABLED=false` in `/srv/vault/.env.server` and restart
`vault-api`. The listener is the only part of the application involved, so the
answer path is unchanged either way. Data in `/srv/vault/shared/observability`
stays; delete it deliberately or not at all.

---

## 8. What it does not do

- **No alerts.** Nothing pages anyone. The existing `vault-health.timer`
  (`ops/health-monitor.sh`, every five minutes, optional Slack webhook) remains
  the alerting path and should stay enabled: `systemctl status vault-health.timer`.
- **`up == 1` is not "answers work".** It means the metrics port answered. The
  health check is what catches an expired Claude login.
- **It cannot see its own VM go down.** Prometheus and Grafana stop with it.
- **No PostgreSQL, Ollama or container metrics.** Only the API and the VM. Slow
  embeddings in the `embedding` stage are the indirect sign of Ollama trouble.
- **Not backed up.** `ops/backup.sh` covers PostgreSQL. Grafana's database holds
  only accounts (the datasource and dashboard are re-provisioned from files),
  and Prometheus history is disposable at 7 days.
- **Answer counts cover `/api/ask` only**, not login or validation failures,
  the proposal builder or the reviewer.
- **One API worker only**, as the application runs today.
