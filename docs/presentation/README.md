# The Vault

An internal knowledge assistant for the consultancy.

A consultant asks a question in plain English and gets an answer built from our
own knowledge, with every claim traceable to its source. When we do not know,
it says so.

---

## The five pieces

| # | Document | What it covers |
|---|---|---|
| 1 | [The Answer Engine](01-rag-pipeline.md) | How a question becomes a cited, trustworthy answer |
| 2 | [The Ingestion Pipeline](02-ingestion-pipeline.md) | How documents become searchable knowledge |
| 3 | [The ClickUp Connector](03-clickup-ingestion.md) | How our own project history becomes answerable |
| 4 | [Accounts and Access](04-login-and-accounts.md) | Who can use it, and how everyone else is kept out |
| 5 | [Keeping Knowledge Current](05-weekly-sweep.md) | How it stays accurate without going stale |

---

## What is built and working

- Question answering with citations, across HubSpot documentation and our own
  project history
- Honest refusal when the answer is not there, rather than a plausible guess
- A public web fallback, clearly labelled, with confidential detail stripped
  before anything leaves the building
- Report upload with a reviewable extracted task list
- Per-person accounts with a full audit trail
- Automatic weekly refresh with deliberately cautious deletion rules

---

## The numbers

| | |
|---|---|
| HubSpot documents indexed | 2,107 |
| Searchable passages | 16,155 |
| Found the right document in the top 10 | 91.7% against an 85% target |
| Ranking quality | 0.806 against a 0.70 target |
| Client records checked through the security gate | 583 |
| Confidential leaks found in that check | **0** |
| False refusals in that check | **0** |

---

## The principle behind every trade-off

**Trustworthiness over cleverness, coverage or speed.**

The measure of success is a consultant using this live, on a client call, and
trusting the answer. That single sentence decided the awkward calls: why the
system refuses rather than guesses, why deletion takes 72 hours and three
confirmations, why client material sits in its own store, and why a security gate
that blocks a legitimate answer is preferable to one that leaks.

---

## What is deliberately not built yet

**Quality scoring of project history.** Every project comment is currently
treated with equal confidence, so a vague claim is indexed like a detailed one.
Designed, understood, and the clear next piece of work.

**Role-based permissions.** Not in scope for this phase, but the groundwork is
laid so that adding it later is a filter rather than a redesign.

---

## Two deviations, both signed off

Approved by management on 2026-09-16. Recorded here because both differ from
the original specification, and a reader should find the decision rather than
discover the difference.

**Generation runs through a cloud model.** Local generation proved unusable on
the target hardware, so the team chose a working product over a compliant one
nobody could use. Client project material is stripped of every identifying
detail before it is sent, and the system refuses to send at all if it cannot
clean the text.

**Accounts are per-person, not the shared login originally specified.** Strictly
more than was asked for: a shared password gives no record of who asked what and
no way to remove one leaver. Sessions can also be revoked instantly, which a
self-contained token cannot.

## How the two paths differ, by design

**Client project questions** run through the protection described above: every
identifying detail is replaced before anything is sent.

**Ordinary product questions** search HubSpot's own public documentation and are
sent as typed. They do not need the same treatment, because the material is
already public and client work has its own dedicated paths.

The practical guidance for consultants is simply that a question about a
specific client belongs on the client path, where the protection is.
