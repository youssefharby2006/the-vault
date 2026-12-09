---
title: "{{Feature name}}"
feature_id: "{{F11}}"
format: role-portal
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
OPTION B: ROLE PORTAL. Sections 1 to 3 are the standard opening, identical in
every feature file. Sections 4 to 7 are one part per reader: use it, build on
it, run it, trust it. Each part must be finishable on its own; a little
repetition between parts is fine. Plain Markdown only: no diagrams, no HTML,
no icons, no colour. Where something must stand out, use a bold notice line
("Must know.", "Warning.", "Caution."). Conventions: templates/README.md.
-->

# {{Feature name}}

> {{One sentence: what the user gets, in plain words.}}

| Status | Tier | Owner | Verified | Surfaces | Leaves the machine |
|---|---|---|---|---|---|
| `{{status}}` | {{n}} | {{team}} | {{date}} at `{{sha}}` | {{browser, Slack, CLI}} | {{no / yes: service, sanitized?}} |

**Must know.** {{The one fact everyone must know. Delete this line if there is
none.}}

| If you are | Read |
|---|---|
| a consultant using it | section 4 |
| a developer changing it | section 5 |
| an operator running it | section 6 |
| a reviewer or manager | section 7 |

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

## 4. Use it

For {{consultants and other end users}}.

### 4.1 How to

1. {{Step.}}
2. {{Step.}}
3. {{Step.}}

```text
{{one real example, input and shortened output}}
```

### 4.2 Syntax

| Form | Meaning | Example |
|---|---|---|
| `{{/command question}}` | {{meaning}} | `{{example}}` |
| `{{/command [task] ["q1","q2"]}}` | {{meaning}} | `{{example}}` |

### 4.3 Limits and refusals

| Limit or refusal | Value or rule | Why |
|---|---|---|
| {{file size, count, type}} | {{value}} | {{reason}} |

### 4.4 Messages and what to do

| You see | It means | Do this |
|---|---|---|
| {{text}} | {{cause}} | {{action}} |

---

## 5. Build on it

For developers.

### 5.1 Step by step

{{One line: the path a request takes.}}

| # | Step | Code | Note |
|---|---|---|---|
| 1 | {{what happens}} | `{{path:line}}` | {{why, if not obvious}} |
| 2 | {{...}} | `{{path:line}}` | {{...}} |

| Branch | Condition | Result |
|---|---|---|
| `{{path:line}}` | {{condition}} | {{next step or outcome}} |

### 5.2 Code map and key code

| Concern | File | Key symbols |
|---|---|---|
| {{entry point}} | `{{path}}` | `{{symbol}}` ({{n}}) |
| {{core logic}} | `{{path}}` | `{{symbol}}` ({{n}}) |

**{{Block name}}**, `{{path:start-end}}`. {{One line: what to look at.}}

```{{language}}
{{excerpt, 5 to 20 lines}}
```

{{Why it is written this way, and what breaks if it changes. Repeat this pair
for each key block, two to five in total.}}

### 5.3 Configuration and data

| Variable | Default | Effect | Safety-critical |
|---|---|---|---|
| `{{VAR}}` | `{{default}}` | {{effect}} | {{yes / no}} |

Stores it reads or writes:

| Store | Schema | Read or write | Note |
|---|---|---|---|
| `{{table}}` | `{{backend/src/db/x.sql}}` | {{R / W / RW}} | {{who else touches it}} |

### 5.4 Rules, invariants and changing it

| Rule that must hold | Enforced in | Breaks if |
|---|---|---|
| {{rule}} | `{{path:line}}` | {{consequence}} |

To change it: **{{change}}** touches {{files, in order}}; update {{tests}}.

### 5.5 Tests

| Test file | Proves | Needs |
|---|---|---|
| `{{backend/tests/test_x.py}}` | {{behaviour}} | {{nothing / Postgres / network}} |

```bash
{{command to run just these tests}}
```

---

## 6. Run it

For operators.

### 6.1 Runtime

| | |
|---|---|
| Runs as | {{API route, loop, systemd unit, CLI}} |
| Starts when | {{always, when VAR=1, by hand}} |
| Healthy looks like | {{`/api/health` field and value, or a log line}} |
| Logs | {{where, and the grep that finds them}} |

**Caution.** {{Anything that can lose or leak data. Delete this line if none.}}

### 6.2 Procedures

**{{Procedure name}}.** {{When to use it.}}

```bash
{{command}}
```

Expected: {{result}}. Verify: {{check}}. Roll back: {{steps, or "not needed"}}.

{{Repeat this block for each procedure.}}

### 6.3 Troubleshooting

| Symptom | Likely cause | Check | Fix |
|---|---|---|---|
| {{symptom}} | {{cause}} | `{{command}}` | {{fix, or a procedure above}} |

---

## 7. Trust it

For reviewers, security and management.

### 7.1 Data handling

| Question | Answer |
|---|---|
| What data does it read? | {{...}} |
| Does anything leave the machine? | {{service, or "no"}} |
| Is it sanitized first? | {{where in the code, or "no, because ..."}} |
| Could a log line hold confidential text? | {{...}} |
| Who can see the result? | {{...}} |

### 7.2 Requirements

| Requirement | Status | Evidence |
|---|---|---|
| {{FR-n: short name}} | {{met / partial / not met / deviated}} | {{test, measurement or ruling}} |

### 7.3 Measurements

| Metric | Target | Result | Measured where and when |
|---|---|---|---|
| {{metric}} | {{target}} | {{value, or "not measured"}} | {{machine, dataset, date}} |

### 7.4 Decisions

| Date | Decision | Record |
|---|---|---|
| {{YYYY-MM-DD}} | {{one sentence}} | {{ADR or doc link}} |

### 7.5 Issues and risks

| Issue | Severity | Impact | Workaround |
|---|---|---|---|
| {{issue}} | {{low / medium / high}} | {{who is affected}} | {{workaround, or "none"}} |

---

## 8. Changelog and confidence

| Date | Change | By |
|---|---|---|
| {{YYYY-MM-DD}} | {{what changed in the feature or this file}} | {{name}} |

| Verified | Assumed | Unknown |
|---|---|---|
| {{what was run or read}} | {{believed, not checked}} | {{nobody knows; who could answer}} |
