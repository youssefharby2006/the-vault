# Keeping the ClickUp index current: the gateway poller

For whoever runs the VM, and whoever changes the connector next. Written
2026-09-22. Covers how new and changed work in the gateway reaches the vector
database on its own, how to switch that on, how to tell it is working, and
what to do when it is not.

The first full ingest is a separate, one-off job:
[`gateway-ingestion-runbook.md`](gateway-ingestion-runbook.md). Do that first.
The poller then keeps the index current from there.

---

## The short version

```bash
# in /srv/vault/.env.server
CLICKUP_SYNC_ENABLED=1
CLICKUP_POLL_INTERVAL_SECONDS=3600
```

```bash
sudo systemctl restart vault-api.service
curl -s localhost:8000/api/health | python3 -m json.tool | grep clickup_sync   # "running"
```

That is all it needs. The API process polls the gateway every hour, and
anything new or changed in the gateway reaches the index within about a day.

---

## How new work gets in

The gateway is a copy of ClickUp that refreshes **once a night, at 02:00**.
Nothing in it changes between refreshes, and the poller is built around that.

Every hour, the poller:

1. **Asks the gateway which snapshot it is serving** (`GET /health`,
   `last_sync_at`). If that is the snapshot the last complete poll already
   read, it stops there: one request, nothing else. That is 23 of every 24
   polls.
2. **After a nightly refresh, lists every task** (13 pages of 500, a few
   minutes) and keeps those updated since the cursor. It starts **24 hours
   behind the cursor**, because the mirror takes minutes to crawl ClickUp: a
   task edited during that crawl arrives the *next* night carrying an older
   timestamp, and a listing strictly after the cursor would never see it.
3. **Reads each of those tasks in full and builds its pages**: the
   description (with custom fields, assignees, hours, checklists) and the
   comment thread (with its evidence tier).
4. **Hashes each page and compares it with what is stored.** New pages are
   chunked, embedded and written. Changed pages replace the old version in a
   single transaction. Unchanged pages cost one lookup and nothing else. This
   is why a re-read is never a re-ingest.
5. **Re-checks what the listing cannot see**, once per refresh: every indexed
   comment thread (editing or deleting a comment does not change the task's
   timestamp), linked Google files (edited in Google, not ClickUp), and the
   attachment references.
6. **Moves the cursor** to the newest task it settled. It never moves past a
   task that failed. It remembers the snapshot as read only if nothing failed
   anywhere, so a poll with any failure is simply repeated in full next hour.

A task that stops qualifying (reopened, archived, moved into a blocked list)
has its pages removed on the poll that sees it. A task the gateway no longer
has at all is removed only by the weekend cleanup sweep, after three misses
across at least 72 hours, and never more than 5% of the index in one sweep.
A gateway error or timeout never counts as a miss.

### What it costs

| Poll | Requests | Time on the VM |
|---|---|---|
| No new snapshot (most hours) | 1 | under a second |
| First poll after a refresh | the listing, 2 per changed task, about 2 per indexed thread for the re-check | **15 to 25 minutes** of reads, plus about 12 seconds per new or changed chunk to embed |
| Weekend cleanup (Friday and Saturday, once each) | 1 per indexed task | about 30 minutes |

Measured on the VM on 2026-09-22: the thread re-check runs at about 137
threads a minute when nothing has changed, so 1,732 indexed threads take
about 13 minutes. Embedding runs on the VM's CPU at about 12 seconds per
chunk (measured over 4,312 chunks), and only changed text is embedded. A
normal day's changes are tens of chunks, so minutes. Answers
to consultants also need an embedding each, and wait behind the poller's
while it embeds, so a big day of changes slows questions briefly.

---

## Is it working?

```bash
# The poller is running inside the API
curl -s localhost:8000/api/health | python3 -m json.tool | grep clickup_sync

# What each poll did: one summary line per poll
journalctl -u vault-api --since "-26 hours" | grep "clickup sync:"
journalctl -u vault-api --since "-26 hours" | grep "already read in full"

# Where the cursor and the snapshot marker are
docker exec -i vault-postgres psql -U vault -d vault_db -c \
  "select name, position, updated_at from sync_cursors where name like 'clickup%';"

# What was indexed most recently
docker exec -i vault-postgres psql -U vault -d vault_db -c \
  "select collection, max(last_indexed) from ingested_documents where origin='clickup' group by 1;"
```

What healthy looks like:

- `clickup_sync` is `running`.
- Most hours log `gateway snapshot N already read in full; nothing to do`.
- Once a day, after 02:00, a `clickup sync:` line shows the real pass, for
  example `12/41 task(s) in scope: 3 new, 2 replaced, 7 unchanged ...`.
- `clickup_gateway_snapshot` in `sync_cursors` moves once a day and matches
  the gateway's `last_sync_at`.
- `max(last_indexed)` moves on days when ClickUp work was finished.

---

## When it is not

| Symptom | Cause | Do this |
|---|---|---|
| `clickup_sync` is `disabled` | `CLICKUP_SYNC_ENABLED` is not `1` | Check there is exactly one line: `grep -n '^CLICKUP_SYNC_ENABLED=' /srv/vault/.env.server`, then restart `vault-api` |
| Every hour runs a full pass | A poll keeps failing somewhere, so the snapshot is never recorded as read | `journalctl -u vault-api \| grep -A3 "clickup sync finished with"` names the first error |
| `the gateway refused the key (401)` | The key was rotated or revoked | Put the new key in `VAULT_GATEWAY_KEY`, restart `vault-api` |
| `gateway ... unreachable` | Off the tailnet, or Forge is down | `python3 /srv/vault/repo/ops/check_forge_gateway.py --env-file /srv/vault/.env.server` |
| Nothing new for days, no errors | The mirror has not refreshed | `curl` the gateway's `/health` and read `age_seconds`; ask Yahya to kick a refresh |
| A scope setting was changed and nothing happened | The snapshot is unchanged, so the poll skipped | Run `ops/clickup_ingest.sh start`: a `--full` pass applies new rules at once |

To force a complete re-read at any time, which is safe and writes only what
changed:

```bash
/srv/vault/current/ops/clickup_ingest.sh start
```

---

## Settings that matter here

| Variable | Default | Meaning |
|---|---|---|
| `CLICKUP_SYNC_ENABLED` | off | Runs the poller inside the API |
| `CLICKUP_POLL_INTERVAL_SECONDS` | 900 in code, 3600 suggested | How often to check. An unchanged snapshot costs one request, so hourly is cheap and catches the refresh within an hour |
| `CLICKUP_GATEWAY_SKIP_UNCHANGED` | 1 | Skip a poll when the snapshot is the one last read in full. `0` polls in full every time (thousands of requests an hour) |
| `CLICKUP_GATEWAY_OVERLAP_HOURS` | 24 | How far behind the cursor the listing starts |
| `CLICKUP_COMMENT_RECHECK_PER_POLL` | 0 (all) | Threads re-read per refresh. With the snapshot skip this runs once a day, so all is affordable |
| `CLICKUP_CLEANUP_ENABLED` | 1 | The weekend sweep that removes tasks the gateway no longer has |

The scope rules (which spaces, lists and statuses are read) are listed in the
runbook, section 1.

## If the source ever changes

Everything above is specific to the gateway, because it is a nightly snapshot.
Pointed at ClickUp's own live API (`CLICKUP_SOURCE=clickup` with a real ClickUp
token), there is no snapshot marker: every poll lists from the cursor with
ClickUp's own "updated since" filter and no overlap, as it did before the
gateway existed. Nothing needs changing to switch back.
