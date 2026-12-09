# Keeping Knowledge Current

The weekend sweep, and why deleting is the dangerous part.

---

## The problem this solves

Knowledge goes stale. HubSpot rewrites its documentation. Projects close, tasks
get deleted, files are removed.

A knowledge base that was accurate at launch and never updated becomes actively
harmful: it answers confidently with last year's process, and the consultant has
no way to tell. Staleness is worse than a gap, because a gap is visible.

So the system re-checks itself. The hard part is not noticing what changed. It
is deciding what has genuinely been deleted.

---

## When it runs

At the weekend, when nobody is using the machine.

Everything shares that one machine: answering questions, encoding new content,
the database. Re-checking thousands of documents is heavy work. Running it
during the week would slow down the consultant on a client call, which is the
one thing the system exists to serve.

Three maintenance jobs share the window: refreshing the knowledge base, cleaning
up removed project data, and clearing out expired sessions.

---

## How it avoids doing unnecessary work

For each document, the system asks the source "has this changed since I last
looked?" using the web's own built-in mechanism for that question.

If nothing changed, the cost is one small request and the work stops there.
Only genuinely changed documents are re-processed.

The system trusts the content itself over the source's claims. Some sites report
a "last modified" date that updates when nothing meaningful did. That date is
treated as a hint, never as proof. The content fingerprint decides.

**Evidence it works:** three consecutive passes over unchanged documents settled
at zero writes.

---

## Deletion, handled with deliberate paranoia

This is the part that earns the most care, because the failure is severe and
silent.

If the system treats a temporary outage as "this document is gone", it deletes
real knowledge. Nobody notices, because nobody knows to look for something that
is no longer there. It surfaces weeks later as "The Vault used to know this."

The rules:

| Rule | Effect |
|---|---|
| A server error or timeout is an outage, never evidence of deletion | A site being down deletes nothing |
| Three consecutive confirmed misses required | One bad run cannot remove anything |
| Those misses must span at least 72 hours | A weekend-long outage cannot satisfy it |
| No single pass may remove more than 5% of a collection | A systemic fault raises an alarm instead of emptying the index |

Only after all four conditions hold is anything removed.

**The target is zero false deletions under simulated outage**, and that is the
number to hold us to.

---

## A real failure this session, and what it teaches

During this work, a maintenance run was started with the wrong scope. The effect
was that most previously indexed content fell outside what that run considered
in scope, and the system correctly concluded those documents were no longer
produced and removed them. **54 of 58 indexed documents were deleted before it
was caught.**

Three things matter about this:

1. **Nothing was lost.** The source is a read-only copy of an intact workspace.
   Everything was restored, and every single removed record was individually
   reconciled and confirmed back.
2. **The code did exactly what it was told.** This was a configuration mistake,
   not a defect in the deletion logic. The safeguards above protect against
   outages, which is a different failure.
3. **It is now written into the project's own guidance**, so the next person
   meets the warning before they meet the trap.

It is included here rather than omitted because it is the honest illustration of
why the deletion rules exist, and of the one gap they did not cover.

---

## Stopping cleanly

Maintenance work runs on background threads that a normal shutdown signal cannot
interrupt. Previously, restarting the system during a maintenance window meant
waiting out the full shutdown timeout, up to two minutes, and then abandoning a
job mid-write anyway.

Each job now checks for a stop signal between documents and between passages. A
restart went from **two minutes to about 2.5 seconds.**

More importantly, a stopped job leaves no mess. It does not mark its work
finished, so the next run resumes exactly where it stopped. A document
interrupted partway keeps its previous version, because the swap only happens
once every piece is ready.

---

## What it also cleans up

**Expired sessions.** Sign-in records only ever accumulated, including ones that
had quietly stopped working days earlier. They are now cleared properly. The
security audit log is deliberately exempt and never purged.

**Removed project references.** Links to documents that a project no longer
carries are marked as removed rather than deleted outright, then forgotten after
90 days. That is housekeeping, and a live reference is never forgotten simply
for being old.

---

## Where it stands

Working: scheduled weekend refresh, cheap change detection, content-based
fingerprinting, the four-condition deletion policy, clean interruption, and
shared cleanup of sessions and stale references.

It is currently switched off on the development machine and switched on for
production, which is the correct arrangement for each.
