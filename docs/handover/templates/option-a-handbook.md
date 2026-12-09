---
title: "{{Feature name}}"
feature_id: "{{F11}}"
format: handbook
status: "{{built | partial | disabled-by-default | experimental | deprecated}}"
tier: "{{1 | 2 | 3}}"
owner_at_handover: "{{name, role}}"
owner_after_handover: "{{team, or unassigned}}"
last_verified: "{{YYYY-MM-DD}}"
verified_at_commit: "{{short sha}}"
prd_refs: ["{{FR-n}}"]
adrs: ["{{ADR-NNN-slug}}"]
---

<!--
OPTION A: HANDBOOK. Sections 1 to 3 are the standard opening, identical in
every feature file. Sections 4 to 13 are this format's own, one topic each,
read top to bottom. Keep every heading and its number; an empty section gets
"None." on one line. No diagrams, no icons, no emoji: use the flow line in
section 1 and the step table in section 4, and plain bold notice lines
("Must know.", "Warning.", "Caution.") where something must stand out.
Density rules and conventions: templates/README.md.
-->

# {{Feature name}}

> {{One sentence: what the user gets, in plain words.}}

| Status | Tier | Owner | Verified | Surfaces | Leaves the machine |
|---|---|---|---|---|---|
| `{{status}}` | {{n}} | {{team}} | {{date}} at `{{sha}}` | {{browser, Slack, CLI}} | {{no / yes: service, sanitized?}} |

**Must know.** {{The one fact everyone must know. Delete this line if there is
none.}}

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
| UC-2 | {{actor}} | {{trigger}} | {{what they get}} | {{command or endpoint}} |

**Out of scope:** {{one line each, with the reason}}

## 3. Interfaces

| Kind | Name | Auth | Purpose |
|---|---|---|---|
| Endpoint | `{{POST /api/path}}` | {{session + CSRF}} | {{one line}} |
| Command | `{{/command [task] question}}` | {{signed in}} | {{one line}} |
| CLI | `{{python -m src.x}}` | {{host access}} | {{one line}} |
| Schedule | {{loop name}} | {{none}} | {{interval or window}} |

---

## 4. How it works

{{One line: the path a request takes.}}

| # | Step | Code | Note |
|---|---|---|---|
| 1 | {{what happens}} | `{{path:line}}` | {{why, if not obvious}} |
| 2 | {{...}} | `{{path:line}}` | {{...}} |
| 3 | {{...}} | `{{path:line}}` | {{...}} |

Branches, and the rules the code holds to:

| Where | Condition | Result |
|---|---|---|
| `{{path:line}}` | {{condition}} | {{next step or outcome}} |
| `{{path:line}}` | {{invariant that must hold}} | {{what happens when it cannot}} |

## 5. User guide

{{One line: the shortest path to a first success.}}

| Form | Meaning | Example |
|---|---|---|
| `{{/command question}}` | {{meaning}} | `{{example}}` |
| `{{/command [task] ["q1","q2"]}}` | {{meaning}} | `{{example}}` |

Limits: {{size, count, file type, rate}}.

| Message the user sees | Means | Do this |
|---|---|---|
| {{text}} | {{cause}} | {{action}} |

## 6. Code map

| Concern | File | Key symbols |
|---|---|---|
| {{entry point}} | `{{path}}` | `{{symbol}}` ({{n}}) |
| {{core logic}} | `{{path}}` | `{{symbol}}` ({{n}}) |
| {{front end}} | `{{path}}` | `{{symbol}}` ({{n}}) |

**{{Block name}}**, `{{path:start-end}}`. {{One line: what to look at.}}

```{{language}}
{{excerpt, 5 to 20 lines}}
```

{{Why it is written this way, and what breaks if it changes. Two or three
lines. Repeat this pair for each key block, two to five in total.}}

## 7. Configuration and data

| Variable | Default | Effect | Safety-critical |
|---|---|---|---|
| `{{VAR}}` | `{{default}}` | {{effect}} | {{yes / no}} |

Stores it reads or writes:

| Store | Schema | Read or write | Note |
|---|---|---|---|
| `{{table}}` | `{{backend/src/db/x.sql}}` | {{R / W / RW}} | {{who else touches it}} |

**Warning.** {{Any setting that leaks data, deletes data, or opens access when
set wrong. Delete this line if none.}}

## 8. Data handling and privacy

| Question | Answer |
|---|---|
| What data does it read? | {{...}} |
| Does anything leave the machine? | {{service, or "no"}} |
| Is it sanitized first? | {{where in the code, or "no, because ..."}} |
| Could a log line hold confidential text? | {{...}} |
| Who can see the result? | {{...}} |

## 9. Failures and troubleshooting

| Failure or symptom | Cause | User sees | Check | Fix |
|---|---|---|---|---|
| {{...}} | {{...}} | {{message}} | `{{command}}` | {{fix, or section 10 procedure}} |

**When unsure, this feature:** {{refuses / abstains / degrades / queues}}.

## 10. Operations

| | |
|---|---|
| Runs as | {{API route, loop, systemd unit, CLI}} |
| Starts when | {{always, when VAR=1, by hand}} |
| Healthy looks like | {{`/api/health` field and value, or a log line}} |
| Logs | {{where, and the grep that finds them}} |

**{{Procedure name}}.** {{When to use it.}}

```bash
{{command}}
```

Expected: {{result}}. {{Verify and roll back in one line each. Repeat this
pair for each procedure.}}

**Caution.** {{Any step that can lose or leak data. Delete this line if
none.}}

## 11. Testing and quality

| Test file | Proves | Needs |
|---|---|---|
| `{{backend/tests/test_x.py}}` | {{behaviour}} | {{nothing / Postgres / network}} |

```bash
{{command to run just these tests}}
```

| Metric | Target | Result | Measured where and when |
|---|---|---|---|
| {{metric}} | {{target}} | {{value, or "not measured"}} | {{machine, dataset, date}} |

## 12. Issues, decisions and changes

| Issue or risk | Severity | Impact | Workaround |
|---|---|---|---|
| {{issue}} | {{low / medium / high}} | {{who is affected}} | {{workaround, or "none"}} |

| Date | Decision | Record |
|---|---|---|
| {{YYYY-MM-DD}} | {{one sentence}} | {{ADR or doc link}} |

To change it: **{{change}}** touches {{files, in order}}; update {{tests}}.
Keep {{invariant}}, because {{consequence}}.

## 13. Changelog and confidence

| Date | Change | By |
|---|---|---|
| {{YYYY-MM-DD}} | {{what changed in the feature or this file}} | {{name}} |

| Verified | Assumed | Unknown |
|---|---|---|
| {{what was run or read}} | {{believed, not checked}} | {{nobody knows; who could answer}} |
