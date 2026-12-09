# ADR-002  Proposal Builder: a bounded wizard over a fact ledger

    Status:  PROPOSED
    Date:    2026-09-02

## Scope statement

This is not a register row. `/build-proposal` is a new product surface that does
not appear in PRD v1.0, and it is a different risk class from everything that
does: every other feature in The Vault is built to avoid asserting anything it
cannot cite, and a proposal is by definition a document of new commitments.

The sprint plan in CLAUDE.md has been redesigned by the team, so the
displacement question that would normally block this ADR is settled outside it.
The PRD itself still does not cover this feature. It is being amended to add
this surface, and the exact version is confirmed separately. That confirmation
does not block M1, because nothing in M1 is reversed by a version number.

## Requirements it must not break

None of these are negotiable by this feature.

- **NFR-1, on-premise internal path.** Outbound traffic stays limited to the
  sanitized fallback query and the pages fetched after it, plus the Claude
  calls that `/review` already establishes as acceptable for sanitized content.
- **FR-12, fail-closed sanitization.** No client-identifying value reaches
  Claude or a search engine. The proposal is the most client-specific document
  the system will ever handle, so this is the hardest test the sanitizer has
  faced.
- **FR-16, no autonomous agents.** Product flows are fixed and auditable. A
  wizard whose next question is chosen by a model sits close to this line, and
  section 3 below is the argument that it stays on the right side.
- **FR-4, FR-15, FR-20, no fabrication.** Resolved by the fact ledger, not by
  prompt discipline.
- **FR-30, no confidential values in logs.** Already satisfied by the
  `VaultTiming` conventions; the new stages inherit them.

## Decision

Build `/build-proposal` as a bounded multi-turn wizard over a client-held
`ProposalState`, in which every commitment in the output traces to a confirmed
fact, sections are generated and regenerated individually against a declared
dependency map, and the draft leaves as an unbranded DOCX that never re-enters
the Vault index.

Five sub-decisions carry that, taken together because none of them stands
without the others.

### 1. The server stays stateless. The client holds the state.

The full `ProposalState` travels with every request. Nothing about a proposal in
progress is stored server-side.

The alternative, a server-side session, forces a choice between persisting the
`EntityRegistry` mapping across turns and rebuilding it per turn. Persisting it
breaks the property that keeps this system defensible: *"Nothing here is
persisted. The mapping lives for one request and dies with it, which is what
keeps the real names off disk."* Rebuilding it per turn makes placeholder
numbering drift between turns, so `[[CLIENT_1]]` would mean different things in
different Claude calls.

Client-held state removes the choice. The registry keeps dying with each
request, sanitization happens on the way out and restoration on the way back,
and a placeholder never has to mean anything across a request boundary. It also
makes the wizard resumable across days for free, which it must be, because
nobody fills in a proposal in one sitting.

Cost: the request grows to tens of kilobytes. The uploaded brief is parsed once
at intake and only its extracted facts are carried, never its text.

### 2. A fact ledger, and export gates on it

Every piece of information in a proposal is a `Fact` with a provenance:

```
Fact
  fact_id      stable within one proposal
  slot_id      which slot it answers
  value        the text or number
  origin       from_document | from_user | from_vault | model_assumed
  evidence     locator ("RFP p. 3") | conversation turn | chunk citation
  confirmed    bool
  commitment   bool    # can the client hold us to this
```

Three rules follow, and they are the whole safety argument:

1. A generated section may only assert facts in the ledger. After generation,
   every number, date and named deliverable in the prose is checked back
   against it. Anything unmatched is flagged, exactly as `/review` drops an
   action item whose finding reference does not resolve.
2. **Any** fact with `origin: model_assumed` blocks export until a human
   confirms it.
3. The draft renders with provenance visible, and export offers a clean version
   and an annotated internal version.

Rule 2 was originally narrower: commitments only, on the reasoning that an
assumed non-commitment was harmless. That was wrong twice over. Tone and
section ordering are generation choices and never become facts, so the
carve-out protected nothing real; and once Vault can draft a proposed solution
(see below), the most consequential model-supplied value in the document sits
in a slot that is not marked as a commitment and would have gone out unread.
The simpler rule is also the correct one.

This is the same mechanism as `finding_id` in the reviewer, moved one level up:
references are validated against things that exist, and what cannot be
validated is refused rather than shown.

### 3. Fixed core slots, budgeted derived questions

Two classes of slot. The model may create only the second, under limits that
live in code rather than in a prompt.

```
Slot
  slot_id       "scope"  |  "scope.historical_data"
  kind          core | derived
  status        empty | answered | deferred | dismissed
  required      bool          # only ever true for core
  commitment    bool
  parent        str | None    # derived only
  prompted_by   str | None    # the fact_id or turn that justified it
```

- A derived slot must name a parent core slot. No orphans.
- A derived slot must cite what prompted it. One that cannot is dropped by the
  parser, which is what stops the model asking generically interesting
  consulting questions.
- `MAX_DERIVED_TOTAL = 8`, `MAX_DERIVED_PER_CORE = 3`,
  `MAX_DERIVED_PER_TURN = 2`. Constants, not instructions.
- A derived slot never gates the plan. Only core slots do.
- One question batch per user turn, two to four questions, never a chain.

**Termination.** The wizard is ready to plan when every core slot is `answered`
or `deferred`. Core slots are a fixed list in code, derived slots never gate,
and derived slots are capped. The maximum number of turns is therefore bounded
by `len(CORE_SLOTS) + MAX_DERIVED_TOTAL`, and the user can jump to the plan at
any point regardless. There is no state in which the wizard can ask forever.

That bound is what makes this a fixed flow with model-chosen content inside it
rather than an agent, and it is checkable rather than a matter of trust.

### 4. Vault may draft a solution, on request, grounded

The consultant is asked for the proposed solution like everything else. When
they do not have one, or want a starting point, they can hand that slot to
Vault. It is not the dead end the first cut of the checklist made it.

Five conditions on that, and they are what keep it inside the no-fabrication
rule rather than outside it.

**Asked first, then offered.** A slot becomes draftable only once the wizard
has actually put the question and the consultant has not answered it. Drafting
a scope nobody was ever asked about is not assistance, it is the wizard writing
the proposal and telling the consultant afterwards. Deferring counts as not
answering, because "I was asked and I do not have one" is exactly the case this
exists for; dismissing does not, because the consultant said it does not apply.

**Offered, never automatic.** Even then, a person presses the button.

**Every factual claim is checked.** The draft is decomposed into the claims it
depends on, and each one goes through `ResearchService`: internal retrieval
first, then the sanitized public search if internal knowledge does not settle
it. A statement resting on a contradicted claim is dropped. One resting on a
claim nothing settles is kept and marked unsettled rather than quietly
asserted.

**Only some slots.** `proposed_solution`, `scope`, `deliverables`,
`assumptions`, `exclusions` and `success_criteria` are draftable.

`client`, `objective` and `current_situation` are not, and never will be: they
are facts about the client that Vault has no way to know, so producing them is
not drafting but inventing.

`timeline` and `pricing` are not, in v1. A date and a number, in the fields
that get signed, and pricing is also the slot most often decided by a partner
rather than by whoever is filling this in. Held back rather than refused on
principle: scope and deliverables are drafted under the same gate, so the
argument for these two is a commercial judgement rather than a technical one.

`draftable` is a capability read from the catalogue and never from a request.
A client that could grant itself one could have a price drafted.

**It lands as `model_assumed`.** Which now means it blocks export until read,
by rule 2 above. The consultant reviews a draft; they do not inherit one.

Honest failure is a first-class outcome here too. If research contradicts the
core of a drafted solution, the stage reports that it could not propose a
feasible one and the slot stays open, rather than proposing something weaker
and not saying so.

### 5. Section-wise generation and selective regeneration

Generation is one model call per section, not one call per document.

This is not a performance optimisation applied later. It is the shape of the
feature from the first commit, for three reasons that hold regardless of which
backend generates:

- A whole-document call is the longest single operation the system would ever
  perform, and a failure loses all of it.
- The edit loop needs to regenerate three sections, not thirteen. That requires
  sections to be independently addressable.
- Progress has to be visible. A person waiting on a proposal needs to watch it
  arrive, not watch a spinner.

Each section declares its dependencies, its shape and a length budget:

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

The dependency column does three jobs at once, which is why proposal types are
not needed in v1:

- **Inclusion.** A section whose facts are absent is omitted. That is how "not
  every proposal needs every section" is answered without a type taxonomy.
- **Order.** Sections generate in dependency order, so the Executive Summary is
  written last and sees finished sections rather than raw facts.
- **Staleness.** Changing the `timeline` fact marks sections 7, 8 and 12 stale,
  plus 1 because it always is. The user is shown "3 sections will be
  regenerated" before it happens.

The shape and budget columns do the other job: a proposal that is a wall of
prose is not a usable draft. Shapes force tables and bullets where a table or a
bullet is the right form, and budgets keep sections tight. They also happen to
bound generation time, which is the point below.

Edits split into two classes with different blast radii. A **ledger edit**
("increase to 16 weeks") changes a fact and regenerates its dependents. A
**prose edit** ("make the executive summary shorter") changes no fact and
regenerates one section under a constraint.

## Rationale

1. **The fabrication risk is structural, so the mitigation must be too.** Every
   other feature refuses to assert what it cannot cite. This one exists to
   produce new assertions, and they are commitments a client can enforce. Only
   a provenance-carrying ledger with a hard export gate turns that from a
   prompt hope into a property.
2. **The privacy property is worth more than server-side convenience.** A
   registry that dies with the request is the cleanest privacy claim this
   system makes. Client-held state preserves it at the cost of a larger
   request body.
3. **A bound beats a prompt.** "Claude may ask follow-up questions" is
   defensible only with a stated termination argument. Budgets and a
   non-gating derived class give one that can be checked by reading the code.
4. **Section-wise generation is right even if generation were fast.** It is
   what makes selective regeneration, partial failure, visible progress and
   conditional inclusion possible. Speed is the fourth reason, not the first.
5. **Almost all of it already exists.** Intake, parsing, sanitization, the
   Claude process manager, the strict-parser pattern, the research service,
   the graph and streaming transport, and the timing instrumentation are
   reused unchanged. The genuinely new parts are the state, the ledger and the
   dependency map.

## Rejected

- **Server-side wizard sessions.** Cleaner request bodies, but forces either
  persisting the placeholder mapping or letting it drift. Rejected on the
  privacy property.
- **Whole-document generation with a later optimisation pass.** Simplest first
  version, but the edit loop, conditional inclusion and partial failure all
  need addressable sections, so the "optimisation" is actually the design.
  Building it twice is the more expensive path.
- **Proposal types in v1.** Would have driven section selection. Rejected
  because the dependency map already answers it, and no evidence yet says
  different categories need different flows. Revisit when one does.
- **A boilerplate clause library in v1.** Rejected as unowned. Nobody has said
  where approved clauses live or who maintains them, and inventing that
  ownership inside this feature is how a dependency becomes a liability.
- **A fully free-form conversation with no fixed slots.** Better UX in the good
  case, no termination argument, and no way to say what "complete" means.
- **A rigid fixed-question wizard.** Terminates trivially, but cannot ask the
  one question a migration-heavy project actually needs, which is the case that
  makes this feature worth building.

## Evidence

Honest position: there is none yet, by choice.

The team's judgement is that local generation on this hardware is too slow for
a document of this size, and the design was chosen not to depend on that being
measured. Section-wise generation with per-section budgets is the right shape
whether a section takes four seconds or forty, and the backend is configurable,
so a measurement changes a setting rather than the architecture.

Two separate things are owed here, and conflating them is how an offline
requirement gets quietly dropped.

**The throughput measurement is a performance question.** Taken once M4 exists.
It decides whether the local path is usable in practice, not whether it works.
The instrument is already in place: the `VaultTiming` `llm_call` lines carry
`output_tokens` and `total_ms`, so the number is a division.

**The offline test is a correctness requirement.** NFR-7 says the internal path
must be verified to work with networking disabled, and a Claude-only generation
path does not satisfy it. So `/build-proposal` must complete end to end on the
local backend with networking off and produce a valid DOCX. Slow is acceptable
there; failing is not. That is an acceptance test in M4 and M5, it is not
optional, and it is independent of which backend is preferred when the network
is available.

## Consequences

**What this commits us to.**

- A `ProposalState` contract shared between the browser and the API, versioned,
  and defensively parsed on both sides. The conversation store already does
  this for reviews and the same discipline applies.
- Every commitment-class fact needs a human confirmation before export. That is
  a real click cost, and it is the price of the guarantee.
- Dropping the clause library means assumptions and exclusions prose is written
  by the model. Both are commitment class, so both fall under the confirmation
  gate. The first thing a clause library buys later is removing that step.
- The dependency map is load-bearing from M4. A section added later without
  declaring its dependencies silently breaks staleness.

**What it costs.**

- Latency is a per-section budget rather than one number, and the Executive
  Summary is regenerated on almost every edit because it depends on everything.
- Two feature surfaces now write documents, and the generated one is checked by
  the other. If `/review` regresses, `/build-proposal` loses its quality gate.

**Generated content stays out of the index, guarded at two levels.**

Generated content in the corpus is how a knowledge base quietly poisons itself.
The specific failure is next quarter's proposal being generated from last
quarter's generated proposal.

The v1 rule has two parts, deliberately at different levels.

*In Proposal Builder:* there is no contribution path at all. Export writes a
file and a human sends it. No code path connects the builder to
`ingestion_pipeline`, and none is added.

*At the ingestion boundary:* a document carries a provenance marker, and one
marked generated is refused at the write. This belongs here rather than only in
the builder, because PRD P0 includes one-click contribution of a reviewed
document into the internal index, and a guard that lives inside one feature is
a guard the next feature bypasses without noticing.

One field and one refusal, defaulting to refuse. Not an approval workflow, not
a review queue. Worth landing with M5 even though nothing can reach it yet, so
that the P0 contribution path is later built against a refusal that already
exists rather than having to add one.

If re-entry is ever supported, it requires explicit human approval and the
document retains provenance that it was generated.

## Interface

- `ModelServer` for all generation, unchanged. New config
  `PROPOSAL_GENERATION_BACKEND` and `PROPOSAL_GENERATION_MODEL`, each
  defaulting to `GENERATION_BACKEND` and `GENERATION_MODEL` rather than to the
  reviewer's settings. The two document-writing paths therefore start on the
  same backend and stay independent of each other.

  That independence is deliberate: they are not the same workload. A review's
  final stage arranges findings that already exist and measured 19 s through
  Claude; a proposal writes thirteen sections from nothing. The likely end
  state is review local and proposal through Claude, and chaining the settings
  would make that combination impossible to express.
- `SanitizationService` and `EntityRegistry`, unchanged. Sanitize on the way
  out, restore once at the payload boundary, exactly as the reviewer does.
- `ClaudeClient` through `ClaudeProcessManager` for every decision: extraction,
  next questions, contradiction detection, edit interpretation. Each gets its
  own `task_type`, so the existing `claude_call` timing lines separate them.
- `ResearchService` for feasibility checks, unchanged.
- A new `ProposalParser` following `ReviewParser`: strict validation, reference
  checking, `ValueError` on anything unusable, and a deterministic fallback in
  the spirit of `review/synthesis.py` where a fallback is meaningful.
- Export behind a `ProposalExporter` protocol with a DOCX implementation, so
  Markdown and later PDF are additions rather than edits.

## Reversal

Cheap until M4. The state, the ledger and the discovery graph are additive and
touch no existing path; deleting the feature would leave the rest of the system
exactly as it is today.

It gets expensive once the first real proposal has been sent to a client from a
draft this produced, because at that point the ledger's provenance record is
the only account of where a commitment came from.

The `PROPOSAL_GENERATION_BACKEND` decision stays cheap to reverse indefinitely,
because it is one setting behind an existing interface.

## Out of scope for v1

Written down so it does not creep back: boilerplate clause library, proposal
types, past proposals in the corpus, PDF and brand templating, rich text
editing, multi-user drafting, learning from previous proposals, and any
automatic send to ClickUp, email or anywhere else. Export writes a file; a
human sends it.

## Milestones

| Milestone | Covers | Mostly new or mostly reused |
|---|---|---|
| M1 Foundations | intake, RFP extraction | new types, reused intake and parsing |
| M2 Discovery | wizard, fact confirmation | new graph, reused Claude and sanitize |
| M3 Gate | completeness, risk checks, plan | reused research, new gate |
| M4 Generation | section generation | reused `GenerationService` |
| M5 Close | self-review, edit, export | reused `/review`, new edit and export |

M1 to M3 de-risks the feature. If discovery does not feel good, nothing after
it matters.

## Open items

1. The PRD version that adds this surface. Confirmed separately, does not
   block M1.
2. The generation throughput measurement, once M4 exists. Performance only.
   The offline acceptance test under NFR-7 is a separate obligation and is not
   optional.
3. Whether the ingestion-boundary refusal lands with M5 as recommended here, or
   with whoever builds the P0 contribution path.
