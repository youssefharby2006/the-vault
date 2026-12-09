# The Vault documentation standard

Written for everyone who writes or maintains documentation for The Vault after
the handover: the interns finishing it and the company engineers inheriting it.

## The rule: one file per feature

Everything about a feature lives in one Markdown file,
`docs/handover/features/<feature-name>.md`: purpose, use cases, user guide, API
guide, internals, configuration, operations, troubleshooting, risks, decisions.
A reader who wants to know anything about the Slack app opens `slack-app.md`,
and nothing else.

- The [feature inventory](../feature-inventory.md) lists the features, their
  file names and the order to write them. It is the index.
- Decisions keep their argument in an ADR in `docs/adr/`, in the format from
  [The-Vault.md section 9](../../../The-Vault.md). The feature file lists the
  decision in one line and links the ADR.

## Plain Markdown only

A feature file uses nothing but standard Markdown: headings, tables, lists,
bold, inline code, fenced code blocks, block quotes, horizontal rules, links,
and the YAML front matter. Not allowed:

| Not allowed | Why | Use instead |
|---|---|---|
| Diagrams: Mermaid, ASCII art, images | Go stale silently, do not diff in review, cost more than they return | A flow line and a step table, below |
| Icons and emoji | Decoration that carries no information | A word |
| Coloured callouts (`> [!NOTE]`, `> [!WARNING]`) | Render as coloured icon panels on GitHub and as stray text everywhere else | A bold notice line: `**Must know.**`, `**Warning.**`, `**Caution.**` |
| HTML: `<details>`, `<img>`, `<br>`, badges | Not Markdown, and does not survive an export to every wiki | A heading and a table |

Three text devices replace the diagrams, and they are usually denser than the
picture was:

| Instead of | Use | Looks like |
|---|---|---|
| A flow chart | A flow line in the summary table | `parse → plan → retrieve → judge → write` |
| A sequence diagram | A step table: number, what happens, code reference | see section 4 of any template |
| A component diagram | A two-column table of calls and callers | `Called by` / `Calls` rows |

## The standard opening

Every feature file starts with exactly this, whichever format it then uses.
A reader who opens any file finds the same six things in the same order: front
matter, name, one-line summary, status bar, the must-know line, then sections
1, 2 and 3 with these titles, columns and row labels. Formats differ from
section 4 onwards, with exactly two permitted additions to the opening:

- **Option B** adds a four-row navigation table after the must-know line, one
  row per reader.
- **Option C** adds an `ID` column to the table in section 3, and writes the
  entry points in sections 1 and 2 as IDs.

````markdown
---
title: "{{Feature name}}"
feature_id: "{{F11}}"
format: "{{handbook | role-portal | spec-sheet}}"
status: "{{built | partial | disabled-by-default | experimental | deprecated}}"
tier: "{{1 | 2 | 3}}"
owner_at_handover: "{{name, role}}"
owner_after_handover: "{{team, or unassigned}}"
last_verified: "{{YYYY-MM-DD}}"
verified_at_commit: "{{short sha}}"
prd_refs: ["{{FR-n}}"]
adrs: ["{{ADR-NNN-slug}}"]
---

# {{Feature name}}

> {{One sentence: what the user gets, in plain words.}}

| Status | Tier | Owner | Verified | Surfaces | Leaves the machine |
|---|---|---|---|---|---|
| `{{status}}` | {{n}} | {{team}} | {{date}} at `{{sha}}` | {{browser, Slack, CLI}} | {{no / yes: service, sanitized?}} |

**Must know.** {{The one fact everyone must know before using or changing this.
Delete this line if there is none.}}

## 1. Summary

| | |
|---|---|
| What it does | {{one line}} |
| Who uses it | {{roles}} |
| Entry points | {{page, command, endpoint, CLI, schedule}} |
| Depends on | {{features, services, tables}} |
| Flow | `{{step → step → step → step}}` |
| Requirements | {{PRD ids, priority}} |
| Deviations | {{what differs from the PRD, with the ruling date, or "none"}} |

## 2. Use cases

| # | Actor | Trigger | Outcome | Entry point |
|---|---|---|---|---|
| UC-1 | {{actor}} | {{trigger}} | {{what they get}} | {{command or endpoint}} |

**Out of scope:** {{one line each, with the reason}}

## 3. Interfaces

| Kind | Name | Auth | Purpose |
|---|---|---|---|
| Endpoint | `{{POST /api/path}}` | {{session + CSRF}} | {{one line}} |
| Command | `{{/command [task] question}}` | {{signed in}} | {{one line}} |
| CLI | `{{python -m src.x}}` | {{host access}} | {{one line}} |
| Schedule | {{loop name}} | {{none}} | {{interval or window}} |
````

## Three candidate formats

Pick **one** and use it for every feature file. All three carry the same
content (see [Coverage](#coverage)); they differ in how they order it after
section 3.

| | A: Handbook | B: Role portal | C: Spec sheet |
|---|---|---|---|
| Template | [option-a-handbook.md](option-a-handbook.md) | [option-b-role-portal.md](option-b-role-portal.md) | [option-c-spec-sheet.md](option-c-spec-sheet.md) |
| Sections 4 and on | 4 to 13, one topic each | 4 to 8, one part per reader | 4 to 11, every row carries an ID |
| Reads like | a manual chapter | four short guides in one file | a datasheet |
| Finds an answer by | section number | reader role | ID, for example `CFG-4` |
| Best for | onboarding, one main audience | mixed audiences | audits, tooling, keeping files identical |
| Weak point | operators scroll past developer detail | a little repetition between parts | facts without a story |

**Recommendation: B, the role portal.** The Vault's readers really are
different people: a consultant using `/clickup`, the engineer changing the
retriever, whoever restarts the VM, and the manager asking what leaves the
machine. Each gets one part to read, and stops there.

Choose **A** if most files will be read end to end by engineers. Choose **C**
if the company will lint or index the files automatically.

## Density rules

Dense is the goal; cramped is the failure. These rules produce both.

1. **Facts in tables, reasons in prose.** A table cell holds at most about
   twelve words. Anything longer becomes a short note under the table.
2. **One lead line per section**, then the tables. Never put two tables back to
   back without a line saying what the second one is.
3. **Five columns is the target, six the maximum.** The identifying column
   comes first.
4. **A section that would be one sentence becomes a row** in the nearest table
   instead.
5. **Breathing room is not optional**: a blank line above and below every
   table, list and code block, and a `---` rule between top-level parts in a
   long file.
6. **At most seven bullets in a row, two levels deep.** More than seven means
   it is a table.
7. **Code excerpts are 5 to 20 lines**, with a line saying what to look at.
   Link the rest.
8. **Say each fact once.** Later sections point back at section 1 rather than
   repeating it.
9. **Keep empty sections**, with `None.` or `Not applicable: {{reason}}` on one
   line. A missing heading looks like an oversight; an empty one is an answer.
10. **Wrap prose at about 80 characters** in the source, so diffs stay
    readable. Tables are exempt.

## Coverage

Whichever format is used, the file answers every row below.

| Content | A | B | C |
|---|---|---|---|
| Front matter, status bar, must-know callout | opening | opening | opening |
| Summary, flow line, requirements | 1 | 1 | 1 |
| Use cases | 2 | 2 | 2 |
| Endpoints, commands, CLI, schedules | 3 | 3 | 3 |
| Step-by-step behaviour | 4 | 5.1 | 4 (STEP) |
| Rules and invariants | 4, 12 | 5.4 | 4 (RULE) |
| Failure modes and troubleshooting | 9 | 4.4, 6.3 | 4 (ERR) |
| User guide, syntax, messages | 5 | 4.1 to 4.4 | 2, 3 |
| Code map and key code | 6 | 5.2 | 5 (MOD, KEY) |
| Configuration | 7 | 5.3 | 5 (CFG) |
| Data stores | 7 | 5.3 | 5 (DATA) |
| Data handling and privacy | 8 | 7.1 | 8 |
| Operations and procedures | 10 | 6.1, 6.2 | 6 (OPS, MON) |
| Tests and metrics | 11 | 5.5, 7.3 | 7 (TEST, MET) |
| Requirement traceability | 1 | 7.2 | 7 |
| Known issues and risks | 12 | 7.5 | 9 (RISK) |
| Decisions | 12 | 7.4 | 10 (DEC) |
| Changelog and confidence | 13 | 8 | 11 |

## Conventions

### Front matter

GitHub renders it as a table and a script can check it, for example to flag
files not verified in 90 days. Option C adds fields; the ones in the standard
opening are required everywhere.

### Status words

| Word | Means |
|---|---|
| `built` | Works end to end, has tests, runs in the default configuration. |
| `partial` | Works, but a named part of its requirement is missing. Say which. |
| `disabled-by-default` | Built and tested, runs only when a flag turns it on. Name the flag. |
| `experimental` | A spike. No product path calls it. |
| `deprecated` | Still in the tree, nothing should call it. Say what replaced it. |

### Evidence labels

| Label | Use when |
|---|---|
| **Verified** | You ran it, or read the code at `verified_at_commit`, and saw it. |
| **Measured** | A number, with the machine, dataset, date and command behind it. |
| **Assumed** | Believed, not checked. Say what would check it. |
| **Unknown** | Nobody knows. Say who could answer. |

A number measured on a development laptop does not transfer to the deployment
VM. Say which machine produced it.

### Layout elements

| Element | Markdown | Use for |
|---|---|---|
| Status bar | one-row table under the title | status, tier, owner, verified, surfaces |
| Key and value block | two-column table with an empty header | the summary, and any set of labelled facts |
| Notice line | `**Must know.**`, `**Warning.**`, `**Caution.**` then the sentence | a fact everyone needs, a dangerous setting, a dangerous step. At most one of each per section |
| Flow line | inline code with `→` | the path a request takes, in one line |
| Step table | number, step, code reference, note | what a sequence diagram would have shown |
| Rule | `---` | between top-level parts of a long file |
| Code block | fenced, with a language | commands, requests, responses, excerpts |

Nothing else. A file that needs an element not in this table probably needs a
shorter section instead.

### Code references, dates, secrets, style

- `path:line` from the repository root, plus the symbol:
  `backend/src/retrieve/hybrid_retriever.py:483` (`HybridRetriever.retrieve`).
  Lines are promised only at `verified_at_commit`; the symbol is durable.
- Absolute dates, `YYYY-MM-DD`. Rulings carry the date and who made them.
- Name environment variables, never their values. No real client names, task
  titles, portal ids, emails or tokens: use `Acme Ltd`, `[[CLIENT_1]]`,
  `vault_xxxxxxxx`.
- Lead each section with the answer. No em dashes. Say what the code does, not
  what it was meant to do; if they differ, that is a known issue.
- Link, do not duplicate.

## Keeping files current

- A pull request that changes a feature's endpoints, events, configuration,
  schema or behaviour updates that feature's file in the same pull request.
- A file whose `last_verified` is over 90 days old, or whose code changed after
  `verified_at_commit`, is re-verified before anyone relies on it.
- Each procedure records when it was last actually run. A procedure nobody has
  run is an assumption.
- A reversed decision is marked, never deleted.

## Review checklist

- [ ] The opening matches the standard exactly, down to the section titles.
- [ ] Plain Markdown only: no diagrams, no icons or emoji, no coloured
      callouts, no HTML. Flow is a flow line and a step table.
- [ ] Every coverage row is answered, or its section says why not.
- [ ] Every `{{placeholder}}` is replaced.
- [ ] Every code reference resolves at `verified_at_commit`.
- [ ] Every number says where and when it was measured.
- [ ] No secrets, no client data.
- [ ] Data handling says whether anything leaves the machine, and where to.
- [ ] Procedures have exact commands and expected results; dangerous steps
      carry a CAUTION callout.
- [ ] Known issues and confidence are honest, not empty.
- [ ] Density rules hold: no wall of prose, no table cell over about twelve
      words, no section without a lead line.
