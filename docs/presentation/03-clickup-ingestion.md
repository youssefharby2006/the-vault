# The ClickUp Connector

Turning the company's own project history into answerable knowledge.

---

## Why this is the valuable part

HubSpot's public documentation tells a consultant how the software works.
It cannot tell them how **we** solved a problem for a client last March, who
did it, what went wrong, or what we charged.

That knowledge lives in ClickUp: 6 spaces, 210 lists, roughly 3,900 tasks, and
thousands of comment threads. The comments in particular are where the real work
product is recorded, and the guidance from the workspace owner is explicit:
"the comments are the actual knowledge base."

---

## We never touch ClickUp directly

This is the most important design decision here, and it was made by the data
owner, not by us.

ClickUp's access tokens have no read-only mode. A token that can read the
workspace can also delete it. That workspace is live production for 98
colleagues.

So the team runs a **gateway**: a service holding a read-only copy of the
workspace, refreshed nightly, served over the private company network. The
Vault talks only to that gateway. The process has no ClickUp credential at all
and no route to ClickUp.

The Vault reads. It never writes: no comment, no status change, no tag, not a
single one.

---

## What we deliberately do not ingest

Access to the workspace is not permission to read everything in it.

| Excluded | Why |
|---|---|
| **The Operations space** | Colleagues' HR records, time off, and billing |
| **The "Access & Credentials" field** | Client portal logins, permanently out of scope |
| **Any credential found in text** | Caught at the security gate and replaced before anything is sent |
| **Anything outside our workspace** | Out of bounds by design |

**One of these was a real near miss worth reporting.** The Operations exclusion
was configured through a setting, and that setting was present in the example
configuration file but missing from the live one. The block was silently
inactive. Any routine collection run would have been free to read colleagues' HR
and billing data.

It is now enforced in the code itself, on by default, and switching it off has
to be a deliberate, explicit act. Verified running in the live system.

**One space is restricted but included:** a private client-delivery space, which
the owner permits us to read on condition its contents stay inside the project
and never appear in anything that leaves the team.

**Template content is labelled as such.** Boilerplate and sample gameplans
chunk and read exactly like real delivered client work. Without a label, a
template could be quoted back as evidence of something we actually built for a
client. Each is now marked.

---

## What we collect from a task

| | |
|---|---|
| **The brief** | The description: what was asked for |
| **The conversation** | Every comment, including threaded replies |
| **The structured detail** | Client, project, work type, complexity, owner, dates |
| **The artifacts** | Links to documents, files and portals the task references |

**Threaded replies matter more than they sound.** In a sample of 29 real
threads there were 338 top-level comments and 155 replies. A connector that
reads only top-level comments loses roughly a third of every conversation, and
disproportionately the part where questions actually get answered.

**Automated bot comments are filtered out.** In one sampled list they were about
a third of all comments, all byte-identical templates carrying no knowledge. Left
in, they would dominate the knowledge base by sheer volume.

---

## How client confidentiality is protected

Client material is stored on our own hardware, in its own separate database
table, kept apart from the general knowledge base so that an ordinary question
can never accidentally surface client work.

When a question does need that material, everything identifying is replaced
before it goes anywhere: client names, people's names, portal IDs, emails,
account numbers, credentials. The model sees placeholders. The real names are
put back in the answer as it reaches the consultant.

**Nothing is being blocked.** Every one of 583 stored client records was put
through the security gate and **583 passed clean: zero leaks, and zero cases of
a legitimate answer being held back.** The protection is invisible in normal
use, which is exactly what it should be.

Behind that sits a last-resort backstop. If the system ever meets text it cannot
confidently clean, it stops rather than sending. That is the specification's
hard requirement for a zero leak rate, and it is what makes the guarantee real
rather than best-effort. **On the current corpus it has never once triggered.**

**One finding from that test is worth telling your managers**, because it is the
clearest evidence the approach works. A live payment-gateway signing key, sitting
in a comment thread from a real client project, was being missed by every
automated check. No unit test found it. It surfaced only because we ran real
stored data through the real security gate. It is caught now, along with the
whole family of similar credential types.

---

## Honest limits

**The corpus was never written to be read this way.** Nobody at the company has
ever been told how to write a work submission comment. There is no template and
no review step. Some threads are excellent. Some genuinely delivered projects
have no usable record at all. That is a property of the source, not a defect in
our system.

**Quality is not yet assessed.** Every thread is currently ingested at equal
confidence. A vague claim ("fixed it, they had the wrong properties") is
indexed exactly like a detailed one. Scoring threads on whether they actually
prove what they claim is identified, designed and deliberately not yet built.
It is the natural next piece of work and the one that most affects how much this
is worth.

**The 583-record verification covers what is loaded today.** A full ingest will
bring text the security gate has never seen. If it ever meets something it
cannot clean, it is built to stop rather than leak, which is the right way round
for client data. The verification should simply be repeated after the first full
run, as it was here.

---

## Where it stands

Working and verified: reading through the gateway, the exclusion rules, task
descriptions, comment threads with replies, structured fields, document
references, and the security gate.

Ready for the production machine, where the full workspace ingest will run.
