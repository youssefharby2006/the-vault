# ClickUp gateway ingestion: what was built, and what changes on the VM

Manager-facing. Written 2026-09-22. PR #43, branch `gateway-connector`.

---

## The short version

The Vault can now read the whole Meticulosity ClickUp workspace through the Forge
gateway and index it **by category**: the right spaces, the right lists, and only
finished work. It labels every comment thread by **how much it actually proves**.
Nothing is re-indexed unless it changed.

It is merged to nothing yet and switched on nowhere. The VM keeps running exactly as it
does today until someone merges the PR and turns the poller on.

---

## What it does

| Area | Rule |
|---|---|
| Operations (HR, time off, billing) | Never read |
| `Admin` lists (one per client, 40 in total) and the spreadsheet import | Skipped by name, so a new client's Admin list is out on day one |
| Templates | Indexed whatever their status, labelled **boilerplate**, never passed off as delivered work |
| Scitecs Operations (private space) | Indexed, labelled **restricted** for future permissions |
| Finished work | `closed`, plus `done` where `done` really means finished (Development, Scitecs) |
| Who did it, how long it took | Assignees, logged and estimated hours, dates and checklists are now searchable |
| Comment threads | Scored **high, medium or low** on named objects, artifacts, coverage of the brief and a stated outcome |

Every thread is kept, but a **low** one says in its own text that it does not show
what was built. The assistant is instructed to present anything taken from it as an
unverified claim. Task descriptions say they are the request, not the record.

The scoring is rule-based, because the VM has no model that could read a thread. It
errs towards under-rating, so a vague claim is labelled rather than trusted.

---

## Outcomes

Checked from the VM before any code was written: the gateway key is on the server,
and `/api/me` and `/health` both answer 200.

**The full first ingest has been run on the VM from the PR branch.** It listed
4,662 tasks and wrote about 1,900 task pages, 1,650 comment threads and 4,400
searchable passages, with no errors. It took **about 17 hours**, not the 1 to 1.5
hours first estimated: turning text into searchable form runs on the VM's processor at
about 12 seconds per passage, and that is 92% of the time. It is a one-off.

After that, the index keeps itself current. Every hour the poller asks the gateway
whether its nightly copy has changed, which costs one request. Once a day, after the
refresh, it picks up only what changed. Details:
[`clickup-gateway-polling.md`](clickup-gateway-polling.md).

---

## What changes on the VM

Nothing changes until someone acts. After the merge, the steps are:

1. **Fix one line.** `/srv/vault/.env.server` has `CLICKUP_SYNC_ENABLED` twice (`=1`
   then `=0`). Delete the first.
2. **Run the first ingest.** It shows a live progress bar, and if it stops for any
   reason, running the same command again continues where it left off:
   ```bash
   /srv/vault/current/ops/clickup_ingest.sh start
   ```
3. **Turn on the hourly poll:** `CLICKUP_SYNC_ENABLED=1`,
   `CLICKUP_POLL_INTERVAL_SECONDS=3600`, then restart `vault-api`.

**Expect:**
- Consultants can ask `/clickup` questions across all client work.
- Answers can name who did a job and how long it took.
- Weak threads come back flagged as unverified rather than as fact.

The full commands and timings are in
[`gateway-ingestion-runbook.md`](gateway-ingestion-runbook.md).

---

## Needs a decision

1. **Credentials inside comments.** The ingestion guide says to strip credentials when
   text is read. The standing ruling from 2026-09-16 stores the text as it is and
   removes credentials before anything reaches the model. One of the two documents
   should change.
2. **Attachments.** The gateway serves none, so files named in a thread cannot be
   opened or indexed. Adding them to the mirror would let The Vault follow a medium
   thread to its evidence.
3. **Who reviews the low-rated threads.** The guide suggests a human queue for them.
   Nothing is built for that yet.

## Not done, on purpose

- Nothing is gated on the **restricted** label yet; role-based permissions come after
  the MVP.
- The high/medium/low rule has not been checked against hand-labelled examples,
  because no labelled set exists.
