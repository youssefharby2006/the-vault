---
title: "{{Feature name}}"
feature_id: "{{F11}}"
format: spec-sheet
status: "{{built | partial | disabled-by-default | experimental | deprecated}}"
tier: "{{1 | 2 | 3}}"
owner_at_handover: "{{name, role}}"
owner_after_handover: "{{team, or unassigned}}"
last_verified: "{{YYYY-MM-DD}}"
verified_at_commit: "{{short sha}}"
prd_refs: ["{{FR-n}}"]
adrs: ["{{ADR-NNN-slug}}"]
depends_on: ["{{F-id}}"]
endpoints: ["{{METHOD /api/path}}"]
env_vars: ["{{VAR_NAME}}"]
tables: ["{{table_name}}"]
external_services: ["{{Claude | Gemini | Tavily | Slack | ClickUp gateway | Notion}}"]
leaves_machine: "{{no | yes-sanitized | yes-unsanitized}}"
---

<!--
OPTION C: SPEC SHEET. Sections 1 to 3 are the standard opening, identical in
every feature file. Sections 4 to 11 are this format's own: every row carries
a stable ID and rows refer to each other by ID ("RISK-2, mitigated by CFG-4,
tested by TEST-3"). Never renumber an ID; a removed row keeps its ID with the
status "removed". The extra front matter repeats the inventory so a script can
index or lint it. Plain Markdown only: no diagrams, no HTML, no icons, no
colour; bold notice lines where something must stand out.

ID prefixes: UC use case, API endpoint, EVT event, CLI command, STEP flow step,
RULE invariant, ERR failure, MOD module, KEY code block, DATA store,
CFG setting, OPS task, MON signal, TEST test, MET metric, RISK issue,
DEC decision. Conventions: templates/README.md.
-->

# {{Feature name}}

> {{One sentence: what the user gets, in plain words.}}

| Status | Tier | Owner | Verified | Surfaces | Leaves the machine |
|---|---|---|---|---|---|
| `{{status}}` | {{n}} | {{team}} | {{date}} at `{{sha}}` | {{browser, Slack, CLI}} | {{no / yes: service, sanitized?}} |

**Must know.** {{The one fact everyone must know, with its ID, for example
RULE-1. Delete this line if there is none.}}

## 1. Summary

| | |
|---|---|
| What it does | {{one line}} |
| Who uses it | {{roles}} |
| Entry points | {{page, command, endpoint, CLI, schedule}} |
| Depends on | {{features, services, tables}} |
| Flow | `{{STEP-1 → STEP-2 → STEP-3 → STEP-4}}` |
| Requirements | {{PRD ids, priority}} |
| Deviations | {{what differs from the PRD, with the ruling date, or "none"}} |

## 2. Use cases

| # | Actor | Trigger | Outcome | Entry point |
|---|---|---|---|---|
| UC-1 | {{actor}} | {{trigger}} | {{what they get}} | {{API-1 / CLI-1}} |
| UC-2 | {{actor}} | {{trigger}} | {{what they get}} | {{API-1 / CLI-1}} |

**Out of scope:** {{one line each, with the reason}}

## 3. Interfaces

| ID | Kind | Name | Auth | Purpose |
|---|---|---|---|---|
| API-1 | Endpoint | `{{METHOD /api/path}}` | {{session + CSRF}} | {{one line}} |
| CLI-1 | Command | `{{python -m src.x}}` | {{host access}} | {{one line}} |

**API-1**, defined in `{{path:line}}`, client `{{frontend path:line}}`.

| Field | Value |
|---|---|
| Request | {{fields and types}} |
| Constraints | {{limits, rejected shapes, or ERR-n}} |
| Success | {{status, body shape}} |
| Errors | {{ERR-n, with status and code}} |

```bash
{{curl example with placeholder credentials}}
```

{{Repeat the pair above for each endpoint. Delete the event table below if the
feature does not stream.}}

| ID | Event | Payload | Terminal | Emitted by |
|---|---|---|---|---|
| EVT-1 | `{{event}}` | {{shape}} | {{yes / no}} | `{{path:line}}` |

---

## 4. Behaviour

| ID | Step | Code | Note |
|---|---|---|---|
| STEP-1 | {{what happens}} | `{{path:line}}` | {{why, if not obvious}} |
| STEP-2 | {{...}} | `{{path:line}}` | {{...}} |

| ID | Rule or invariant | Enforced in | Tested by |
|---|---|---|---|
| RULE-1 | {{rule}} | `{{path:line}}` | {{TEST-n}} |

| ID | Failure | User sees | Logged | Recovery |
|---|---|---|---|---|
| ERR-1 | {{condition}} | {{message}} | {{log line}} | {{automatic / OPS-n}} |

## 5. Implementation

| ID | Path | Responsibility | Key symbols |
|---|---|---|---|
| MOD-1 | `{{path}}` | {{one line}} | `{{symbol}}` ({{n}}) |

**KEY-1**, `{{path:start-end}}`. {{One line: what to look at.}}

```{{language}}
{{excerpt, 5 to 20 lines}}
```

{{Why it is written this way, and what breaks if it changes. Repeat for each
key block, two to five in total.}}

| ID | Store | Schema | Read or write | Note |
|---|---|---|---|---|
| DATA-1 | `{{table}}` | `{{backend/src/db/x.sql}}` | {{R / W / RW}} | {{who else touches it}} |

| ID | Variable | Default | Effect | Safety-critical |
|---|---|---|---|---|
| CFG-1 | `{{VAR}}` | `{{default}}` | {{effect}} | {{yes / no}} |

## 6. Operations

| ID | Task | Command | Expected | Risk |
|---|---|---|---|---|
| OPS-1 | {{task}} | `{{command}}` | {{result}} | {{low / medium / high}} |

| ID | Signal | Where | Healthy | Alert when |
|---|---|---|---|---|
| MON-1 | {{signal}} | {{endpoint or log}} | {{value}} | {{threshold}} |

**Caution.** {{Any OPS row that can lose or leak data, by ID. Delete if none.}}

## 7. Assurance

| ID | Test file | Proves | Needs |
|---|---|---|---|
| TEST-1 | `{{backend/tests/test_x.py}}` | {{RULE-n or UC-n}} | {{nothing / Postgres}} |

| ID | Metric | Target | Result | Measured where and when |
|---|---|---|---|---|
| MET-1 | {{metric}} | {{target}} | {{value, or "not measured"}} | {{machine, dataset, date}} |

| Requirement | Status | Evidence |
|---|---|---|
| {{FR-n}} | {{met / partial / not met / deviated}} | {{TEST-n, MET-n, DEC-n}} |

## 8. Data handling

| Question | Answer | Evidence |
|---|---|---|
| Leaves the machine | {{no / service}} | {{STEP-n}} |
| Sanitized first | {{yes / no}} | {{RULE-n or DEC-n}} |
| Confidential text in logs | {{no / risk}} | {{RISK-n}} |
| Who sees the result | {{...}} | {{RULE-n}} |

## 9. Risks and issues

| ID | Issue | Severity | Mitigation | Status |
|---|---|---|---|---|
| RISK-1 | {{issue}} | {{low / medium / high}} | {{CFG-n / OPS-n / none}} | {{open / accepted / fixed}} |

## 10. Decisions

| ID | Date | Decision | Record |
|---|---|---|---|
| DEC-1 | {{YYYY-MM-DD}} | {{one sentence}} | {{ADR or doc link}} |

## 11. Changelog and confidence

| Date | Change | IDs affected | By |
|---|---|---|---|
| {{YYYY-MM-DD}} | {{change}} | {{API-2, CFG-3}} | {{name}} |

| Claim | Label | Evidence |
|---|---|---|
| {{claim}} | {{Verified / Measured / Assumed / Unknown}} | {{how it was checked}} |
