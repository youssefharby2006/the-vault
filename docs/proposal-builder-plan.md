# Proposal Builder: what is built and what is left

Working notes for `/build-proposal`, on branch `proposal-builder`.
The decisions behind all of this are in [ADR-002](adr/ADR-002-proposal-builder.md).
This file is the build sheet: files, functions, logic, milestones.

Last updated 2026-09-06, after M5.

---

## The idea in one paragraph

A consultant answers a checklist in their own words and Vault assembles a
proposal. It reads an uploaded brief first so it does not ask for what the
brief already says. It never invents a commitment: every price, date and scope
boundary in the finished document traces back to something a person said or a
document stated, and anything a model filled in has to be confirmed before the
file can leave.

    Intake → Discovery → Completeness → Plan → Generate → Review → Edit → Export
                 ↑___________________________________________________|

---

## Status

| Milestone | What it covers | State |
|---|---|---|
| **M1** | Types, slot catalogue, fact ledger, brief intake and extraction | **Done** |
| **M2** | The discovery turn, budgets, endpoints, checklist UI | **Done** |
| **M3** | Drafting a slot, completeness and risk checks, the plan screen | **Done** |
| **M4** | Section generation, one call per section | **Done** |
| **M5** | Self-review, the edit loop, DOCX export, the corpus guard | **Done** |

349 backend tests passing. Frontend builds clean.

---

## Three rules everything obeys

Worth knowing before reading any of the code.

**1. The model proposes, the code decides.** Which slots may be asked about is
computed in code. Whether a follow-up is allowed is decided by a parser against
budgets in code. The model phrases things and reads things. It never sets a
commitment flag, never adds a checklist slot, never decides what blocks.

**2. The server holds nothing between turns.** The whole state travels with
each request and lives in the browser in between. That is what lets the
sanitization registry die with every call.

**3. Sanitize out, restore once.** The ledger holds real names because a person
reads it. Every one is replaced before a prompt is built and put back after the
response is parsed, inside one request.

**4. Anything the model made up is read before it leaves.** `model_assumed` is
the only origin that blocks export, and it blocks regardless of whether the slot
is marked binding. Vault can draft a proposed solution, and a drafted solution
is exactly what must not go out unread.

---

## What exists now

### `backend/src/proposal/model.py` — the types

| Symbol | What it is |
|---|---|
| `Fact` | one value, plus `origin`, `evidence`, `confirmed`, `commitment` |
| `Fact.needs_confirmation` | the export gate in one property: `model_assumed` and not confirmed |
| `Slot` | one thing the proposal needs to know, core or derived |
| `ProposalState` | the whole draft: turn, slots, facts, brief, known entities, pending questions |
| `BriefRef` | that a brief was read, and what came of it. Not its text |
| `KnownEntity` | a literal already established as confidential, carried across turns |
| `Question` | one thing being asked now, and which slot it fills |
| `fact_id_for(slot_id, value)` | stable id from content, so re-reading does not duplicate |

### `backend/src/proposal/slots.py` — the catalogue and the limits

`CORE_SLOTS`, eleven of them. Eight required, three recommended.

| Slot | Required | Binding |
|---|---|---|
| client, objective, current_situation, proposed_solution | yes | no |
| scope, deliverables, timeline, pricing | yes | **yes** |
| assumptions, exclusions | no | **yes** |
| success_criteria | no | no |

`MAX_DERIVED_TOTAL = 8`, `MAX_DERIVED_PER_CORE = 3`, `MAX_DERIVED_PER_TURN = 2`.

Helpers: `core_slot()`, `initial_slots()`, `is_commitment()`.

**The termination argument lives here.** Only required core slots block. Derived
slots never block and are capped. So the wizard cannot ask more than
`len(required) + MAX_DERIVED_TOTAL` things, and the consultant can move on at
any point regardless.

### `backend/src/proposal/ledger.py` — operations on facts

Pure functions over lists, because the server is stateless.

| Function | Answers |
|---|---|
| `make_fact()` | builds one, deriving id and commitment rather than taking them |
| `upsert()` / `upsert_all()` | add or replace, keyed on content |
| `confirm(facts, fact_id)` | the only way past the export gate |
| `slot_status(slot, facts)` | answered / empty / deferred / dismissed, **derived not stored** |
| `blocking_slots(state)` | required core slots still empty |
| `is_plan_ready(state)` | nothing blocking |
| `recommended_gaps(state)` | the three optional slots still empty |
| `unconfirmed_assumptions(state)` | what stands between this and an export: anything `model_assumed` and unread |
| `can_export(state)` | nothing unconfirmed |
| `derived_slots(state, parent=None)` | for enforcing the budgets |
| `draftable_slots(state)` | slots Vault may propose an answer for: allowed, asked, unanswered |

### `backend/src/proposal/intake.py` — reading an upload

`collect_brief(uploads)`. A thin seam over `review.intake.collect_documents`,
differing in one place: **an empty upload is legitimate**, because "build from
scratch" is one of the two ways in.

### `backend/src/proposal/service.py` — reading the brief

`ProposalService.extract_facts(documents, slots) -> ExtractionResult`

Sanitizes each document, asks Claude which slots the brief settles, validates,
returns facts with `from_document` provenance and a real locator. One document
failing costs that document. Finding nothing is a good outcome: it means the
wizard asks.

### `backend/src/proposal/discovery.py` — one turn

`DiscoveryService.take_turn(state, message) -> TurnResult`

`askable_slots(state)` computes what may be asked, required first, then
follow-ups (topical, because attached to something just said), then optional.

`entities_from_registry(registry)` carries confidentiality forward.

### `backend/src/proposal/parser.py` — validation

`ProposalParser.parse_fact_extraction()` and `DiscoveryParser.parse()`.
Every limit in ADR-002 is applied here. Drop reasons are counted into
`DiscoveryTurn.dropped` and logged, so a wizard misbehaving is diagnosable from
a trace rather than a transcript.

A follow-up is refused when it: has no core parent, cannot name the `fact_id`
that prompted it, duplicates an existing slot or question, or is over any of
the three budgets.

### `backend/src/proposal/wire.py` — the trust boundary

`state_to_dict()` / `state_from_dict()`. The state comes back from a browser,
so it is user input. Core slots are rebuilt from the catalogue, commitment
flags and fact ids are recomputed, `required` is never read for a derived slot,
and the derived budget applies to what arrives.

### API

| Endpoint | Shape |
|---|---|
| `POST /api/proposal/start` | multipart: files + message. Reads the brief, then takes turn 1 |
| `POST /api/proposal/turn` | JSON: `{state, message}`. One answer in, next questions out |

Both return `{state, questions, progress, latency_ms}`. Plain JSON, not SSE:
a turn is one call producing a structure. A failed turn returns the state
unchanged, so it costs the turn rather than the proposal.

### Frontend

| File | What it does |
|---|---|
| `lib/proposal-api.ts` | types, transport, localStorage draft, `statusOf()` derived the same way the server derives it |
| `pages/ProposalPage.tsx` | the page: rail, conversation, composer |
| `components/proposal/ProposalChecklist.tsx` | the rail |

Route `/build-proposal`, in `nav.config.ts` and `router.tsx`.
`/build-proposal` typed in the chat composer navigates here.

---

## What is left

### M3 — Drafting, completeness, risk, and the plan  (built)

**Files**

| File | Contents |
|---|---|
| `proposal/draft.py` | Vault drafts a slot and checks it |
| `proposal/checks.py` | the detectors |
| `proposal/plan.py` | assembling the plan view |
| `components/proposal/ProposalPlan.tsx` | the plan screen |

#### Drafting a solution

The consultant is asked for the proposed solution like everything else. When
they do not have one, they hand the slot to Vault instead of being stuck on it.

**Draftable slots**, a `draftable: bool` on the catalogue entry:

| Slot | Draftable | Why |
|---|---|---|
| proposed_solution | yes | the case this exists for |
| scope, deliverables | yes | the consultant was asked and had no answer |
| assumptions, exclusions, success_criteria | yes | standard shapes, a starting point saves real time |
| client, objective, current_situation | never | facts about the client that no research can check |
| timeline, pricing | yes | under the same gate as everything else |

**The precondition, already built.** `ledger.draftable_slots(state)` returns
slots where all three hold: the catalogue allows it, the wizard has asked, and
nothing answers it yet. Deferred counts as unanswered ("I was asked and I do
not have one"); dismissed does not ("it does not apply").

`Slot.asked` is set in `discovery._fold` when a question goes out and only ever
becomes true. It crosses the wire and is accepted; `draftable` crosses the wire
and is ignored, because one is conversation history and the other is a
capability. The boundary that matters is the export gate, not this.

```
draft.for_slot(state, slot_id, claude, research) -> DraftResult

    0. Refuse unless slot_id is in draftable_slots(state).

    1. Claude drafts a candidate from what is already known: client,
       objective, current situation, and any scope already given.
       It returns the draft as 2-5 statements, plus the factual
       claims each statement depends on.

    2. Each claim becomes an InformationNeed and goes through the
       existing ResearchService: internal retrieval, then the
       sanitized public search when internal knowledge does not
       settle it. Reuse, not new code. external_gate already fails
       closed on a query it cannot clean.

    3. Claude reconciles claim against evidence: supported,
       contradicted, or unsettled.

    4. A statement resting on a contradicted claim is dropped.
       One resting on an unsettled claim is kept and marked, never
       quietly asserted.

    5. Surviving statements land as facts with origin=model_assumed
       and evidence = the citation that supports them.

DraftResult
    facts        list[Fact]          origin=model_assumed
    evidence     list[Evidence]      what each rests on
    unsettled    list[str]           claims nothing could settle
    refused      str | None          set when nothing feasible survived
```

**Logic**

- **Asked for, never automatic.** An unanswered slot stays unanswered until a
  person presses the button. Quietly filling a blank because the consultant
  skipped a question is inventing the proposal.
- **Refusing is a real outcome.** If research contradicts the core of the
  draft, `refused` is set, the slot stays open, and the wizard says so. A
  weaker proposal that does not admit it is worse than none.
- **It blocks export until read.** `model_assumed` now always gates, so the
  consultant reviews the draft rather than inheriting it.
- Runs on the sanitized ledger like every other outbound call, restored at the
  API boundary.

**New endpoint:** `POST /api/proposal/draft` taking `{state, slot_id}`,
returning `{state, draft, evidence, unsettled, refused}`.

**UI:** a slot the wizard is currently asking about gets "Let Vault draft
this". The result renders with its evidence visible and a confirm action per
statement, because confirming is what clears the export gate.

#### Completeness and risk

**Functions**

```
checks.missing_risks(state) -> list[Risk]
    Fixed checklist, no model. Support period, acceptance criteria,
    change control, data ownership, assumptions, exclusions.

checks.contradictions(state, claude) -> list[Risk]
    One Claude call over the ledger. Must cite the fact_ids it compares.
    A contradiction that cannot name two facts is dropped.

checks.feasibility(state, research_service) -> list[Risk]
    Reuses ResearchService. "The proposal promises custom objects, which
    need Professional; the brief does not state the tier."
    Every one carries a citation or is dropped.

plan.build(state, risks) -> ProposalPlan
    Client, project, scope, timeline, deliverables, pricing model,
    what is missing, what was assumed, what is unconfirmed.
```

**Logic**

- A risk is never a claim the corpus cannot support. Anything ungrounded is
  phrased as a question, not a statement. "Migration, integrations and training
  inside eight weeks is a lot. Is that agreed with the client?"
- The plan screen is where commitments get confirmed. `can_export()` is
  rendered here so the gate is visible before generation, not after.
- Confirming a fact calls `ledger.confirm()` and returns a new state.

**New endpoint:** `POST /api/proposal/plan` taking a state, returning
`{plan, risks, progress}`.

The plan screen is also where drafted statements get confirmed, since that is
what clears the export gate.

---

### M4 — Generation  (built)

**New files**

| File | Contents |
|---|---|
| `proposal/sections.py` | the section catalogue and dependency map |
| `proposal/generate.py` | one call per section |
| `proposal/prompts.py` | add `build_section_prompt()` |

**The section catalogue.** Each entry declares dependencies, shape and budget.
The dependency column does three jobs: inclusion, order, and staleness.

| # | Section | Depends on | Shape | Budget |
|---|---|---|---|---|
| 1 | Executive Summary | everything | prose | 120-180 w |
| 2 | Understanding of the Client | client, current_situation | prose | 100-150 w |
| 3 | Objectives | objective | bullets | 3-6 |
| 4 | Proposed Solution | proposed_solution, scope | prose + bullets | 150-250 w |
| 5 | Scope of Work | scope, exclusions | grouped bullets | 5-12 |
| 6 | Deliverables | deliverables | table | 3-10 rows |
| 7 | Project Approach | proposed_solution, timeline | phase bullets | 3-6 |
| 8 | Timeline | timeline, scope, deliverables | table | 3-8 rows |
| 9 | Roles and Responsibilities | role facts | table | conditional |
| 10 | Assumptions | assumptions | bullets | conditional |
| 11 | Out of Scope | exclusions | bullets | conditional |
| 12 | Pricing | pricing, scope, timeline | table | TBD allowed |
| 13 | Next Steps | derived | bullets | 3-5 |

**Functions**

```
sections.included(state) -> list[SectionSpec]
    A section whose facts are absent is omitted. This is how
    "not every proposal needs every section" is answered without
    proposal types.

sections.stale_for(changed_slot_ids) -> list[str]
    Which sections a fact change invalidates. Executive Summary
    is always in the list.

generate.section(state, spec) -> Section
    One model call. Sanitized in, restored at the payload boundary.

generate.traceable(section, state) -> list[str]
    Every number, date and named deliverable in the prose, checked
    back against the ledger. Anything unmatched is flagged.
```

**Logic**

- One call per section, not per document. This is the architecture, not an
  optimisation: the edit loop needs addressable sections, a failure should not
  lose the whole document, and progress has to be visible.
- Generate in dependency order so the Executive Summary sees finished sections.
- New config `PROPOSAL_GENERATION_BACKEND` / `PROPOSAL_GENERATION_MODEL`,
  defaulting to `GENERATION_BACKEND` / `GENERATION_MODEL`. Independent of the
  reviewer's setting, so "review local, proposal through Claude" is expressible.
- **NFR-7:** the whole thing must complete on the local backend with networking
  off. Slow is acceptable there; failing is not. That is an acceptance test,
  separate from measuring throughput.

**This is the stage that streams.** SSE arrives here, per section.

---

### M5 — Review, edit, export  (built)

**Files**

| File | Contents |
|---|---|
| `proposal/edits.py` | interpreting an edit instruction |
| `proposal/export.py` | `ProposalExporter` protocol + DOCX |
| `ingestion_pipeline/provenance.py` | what may enter the corpus |
| `components/proposal/ProposalEditor.tsx` | the edit box and its confirmation |

**Functions**

```
edits.interpret(instruction, state) -> LedgerEdit | ProseEdit
    Two classes with different blast radii.
      "increase to 16 weeks"          -> LedgerEdit, changes a fact
      "make the summary shorter"      -> ProseEdit, one section, no fact
    A LedgerEdit marks its dependents stale and shows
    "3 sections will be regenerated" before doing it.

export.to_docx(draft, state, annotated=False) -> bytes
    Heading styles so Word's navigation pane works. Tables for
    deliverables, timeline, roles, pricing. No branding, no PDF.
    `annotated` marks provenance for internal review.

export.blocked_reason(state) -> str | None
    None when can_export(state). Otherwise names the unconfirmed
    commitments.
```

**Endpoints**

| Endpoint | Shape |
|---|---|
| `POST /api/proposal/edit` | `{state, instruction, written}` in; the interpretation and the blast radius out. Does not perform it |
| `POST /api/proposal/export` | `{state, sections, annotated}` in; a docx out, or 409 naming the unconfirmed values |

`/api/proposal/generate` also gained `notes`, a rewrite instruction per
section, which is how a prose edit reaches the model.

**How an edit is decided.** The interpreter classifies; the code settles
everything else. A ledger edit's blast radius comes from `stale_for`, filtered
to sections that were actually written. Authorship comes from
`unsupported_figures`: every figure in the new value has to appear in what the
person typed, or the value lands `model_assumed` and blocks the export.
Replacement is by slot, not by fact id, which is the only definition that
survives sanitization.

**Self-review.** The draft goes through the existing `/review` pipeline as
plain text. Pure reuse: same readiness verdict, same checklist. Plain text
rather than the exported file so the check does not depend on having already
confirmed everything in it, which is exactly when it is worth running. The
result is held in page state, not saved: a review describes the document as it
was, and a stored one would still be on screen after an edit, describing a
document that no longer exists.

**The guard.** Generated content must not enter the Vault index. Two levels:
the builder exposes no contribution path at all, and the ingestion boundary
refuses a document that is not declared as fetched. `admit()` runs in
`_ingest_document`, outside the failure barrier, so a refusal raises rather
than being absorbed into a zero. Undeclared is the default, so a path that
never considered provenance is stopped rather than trusted.

---

## Explicitly not in v1

Boilerplate clause library. Proposal types. Past proposals in the corpus.
PDF and brand templating. Rich text editing. Multi-user drafting. Learning
from previous proposals. Any automatic send anywhere.

---

## Open items

1. **Nobody has run the whole flow against the real stack.** Every stage has
   been tested against fakes and through TestClient. The first live run is
   where the assumptions get tested.
2. **The NFR-7 offline test.** Generation must complete on the local backend
   with networking off. Slow is acceptable there; failing is not. An acceptance
   test, and not optional.
3. Generation throughput, measured after M4. Performance only, and separate
   from item 2.
4. The PRD version that adds this surface. Confirmed separately, does not block.
5. Whether the derived budgets (2 per turn, 3 per parent, 8 total) feel right
   in real use. The `discovery dropped {...}` log lines are the evidence.
6. Roles and Responsibilities is in the section table above and not in
   `sections.py`, because no slot feeds it. Either add a `roles` slot or strike
   the row; leaving both is how the sheet starts lying.

---

## Running it

```bash
cd backend && uv run --project . python -m pytest tests -q
```

`tests/conftest.py` puts `src` on the path, so that command works as written.

```bash
cd frontend && npm run build
```

The wizard is at `/build-proposal`, or type `/build-proposal` in the chat
composer.
