# Proposal builder

Tier 2. Built, but never run end to end on the real stack.

Turns an uploaded client brief into a DOCX proposal through a bounded wizard
over a fact ledger.

Code: `backend/src/proposal/`, `frontend/src/pages/ProposalPage.tsx`,
`frontend/src/components/proposal/`. Decision: ADR-002 (proposal builder),
which is a different ADR-002 from the session-authentication one; cite it by
slug.

## How a user reaches it

Type `/build-proposal` in the composer, or open `/build-proposal` directly.

## The fact ledger

Every value in a proposal is a `Fact` that records where it came from:

| Origin | Meaning |
|---|---|
| `from_document` | Read out of the uploaded brief, with a locator such as `p. 3` |
| `from_user` | The consultant said it |
| `from_vault` | Retrieved from internal knowledge, with a citation |
| `model_assumed` | Nobody said it; the model filled it in |

A fact also carries `confirmed` and `commitment`. `commitment` is set from the
slot catalogue rather than by whatever produced the fact: whether a client can
hold the company to a timeline is a property of timelines, not a judgement to
be made per fact and certainly not by a model.

Slots are the things a proposal needs to know. Core slots are a fixed list in
`proposal/slots.py` and are the only ones that gate the plan. Derived slots are
follow-up questions a particular brief earns; they are capped and non-gating,
and always cite what prompted them.

`proposal/ledger.py` answers the two questions the feature is built around, and
computes both from the facts rather than tracking them alongside, so there is
no second copy of the truth:

- **Is the plan ready?** Every required core slot is answered or deferred.
- **Can this be exported?** Nothing the model invented is still unconfirmed.

## Endpoints

All session-gated, all in `api.py`:

| Route | Purpose |
|---|---|
| `POST /api/proposal/start` | Upload the brief, extract facts into the ledger |
| `POST /api/proposal/turn` | One wizard turn: answer, defer, or ask |
| `POST /api/proposal/draft` | Draft values for slots that can be drafted |
| `POST /api/proposal/plan` | Build the plan once the ledger allows it |
| `POST /api/proposal/generate` | Generate sections, streamed over SSE |
| `POST /api/proposal/edit` | Interpret and apply an edit to prose or to the ledger |
| `POST /api/proposal/export` | Produce the DOCX, refused while an assumption is unconfirmed |

**The server holds nothing between turns.** The browser sends the whole
proposal state every time, and `proposal/wire.py` converts it in and out. That
is what makes the builder safe to run on a stateless API.

Twelve sections are defined in `proposal/sections.py`: executive summary,
understanding of the client, objectives, proposed solution, scope of work,
deliverables, project approach, timeline, assumptions, out of scope, pricing
and next steps.

## Sanitization and provenance

Every model call is sanitized through `_sanitize_state` before it leaves,
restoring names at the API boundary. The brief is the most client-specific
document the product handles.

A generated proposal can never enter the corpus. There are two independent
reasons: the builder exposes no contribution path at all, and
`ingestion_pipeline/provenance.py` refuses `GENERATED` documents at the
ingestion boundary.

`PROPOSAL_GENERATION_BACKEND` selects the writer independently of the reviewer,
because the two are not the same workload: a review arranges findings that
already exist, a proposal writes a dozen sections from nothing.

## Storage

Saved proposal sessions live in the browser's `localStorage`
(`frontend/src/lib/proposals/`). They do not move between browsers and are lost
if the browser is cleared.

## Watch out

- **Nobody has run the whole flow live on the real stack.** See
  `docs/proposal-builder-plan.md`.
- ADR-002-proposal-builder says 13 sections and that timeline and pricing are
  not draftable. The code has 12 and both are draftable.
