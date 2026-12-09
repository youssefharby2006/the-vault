# ADR-001  Separate React front end for the browser UI

    Status:  PROPOSED
    Date:    2026-07-29

## Register row

Section 6, row 16, **API and UI**. Currently OPEN. Candidates in circulation:
a Python API framework plus a rapid Python UI, or a separate JavaScript front
end. Neither validated.

## Requirements it serves

- FR-1, natural-language question in and answer out through a web UI
- FR-5, citations resolve to title, source URL and heading path, and are clickable
- FR-14, external answers are labelled and **visually distinct** from internal ones
- FR-20 and FR-21, tasks presented for human review with confirm, edit, discard
- FR-26, login gates every core endpoint
- Section 7, internal-path p95 under 15 s and 3 to 5 concurrent employees

## Decision

Build the browser UI as a separate React 19 and TypeScript single-page
application, styled with Tailwind CSS v4 and shadcn/ui primitives over Radix,
served as static assets. Keep it strictly presentational in this increment: no
API client, no transport, no schema.

## Rationale

1. **FR-14 is a design requirement, not a formatting one.** Making an external
   answer unmistakably different from an internal one, at a glance, on a live
   client call, needs real control over colour, elevation and layout. A rapid
   Python UI toolkit gives that only by fighting it.
2. **Streaming plus citation interaction plus review tables is three different
   interaction models** in one product. That is the range a component framework
   is for.
3. **The review UI in FR-20 is genuinely stateful:** per-row edit, confirm and
   discard against a validated schema, before any export. This is where rapid
   Python UI frameworks are weakest, because their rerun-the-script model makes
   fine-grained local state awkward.
4. **Static assets shift work off the shared machine.** The Mac mini's memory
   and CPU are contended by generation, embedding, reranking and storage. A
   static bundle served over LAN costs almost nothing to serve, whereas a
   server-rendered Python UI adds a per-session process to the box that is
   already the binding constraint.
5. **It keeps the front end swappable, per constraint 8.** The UI talks to an
   HTTP surface and knows nothing else, so it can be replaced or removed
   without touching retrieval or serving.

## Rejected

- **Python API plus a rapid Python UI.** Fastest to a demo and one language
  across the team, which is a real advantage with 8 weeks and 3 developers.
  Lost on FR-14 and FR-20: the visual distinctness requirement and the
  per-row review state are exactly its weak points, and both are P0. Worth
  reopening if front-end work becomes the schedule bottleneck.
- **Server-rendered templates with light interactivity.** Cheapest to operate
  and no build step. Lost on streaming plus citation interaction, which would
  end up as hand-written JavaScript with no component model, which is the worst
  of both.
- **A meta-framework with server-side rendering.** Adds a Node process to the
  contended machine for no benefit: this is an authenticated internal tool with
  no SEO requirement and no cold-start audience.

## Evidence

Currently **none**. This is a recommendation from requirements, not a
measurement, and that is the weakest part of it.

What would settle it, and the cost: a two-day spike in Week 1 building the same
vertical slice twice, once per candidate. The slice is the report-review table
from FR-20 with confirm, edit and discard on ten rows, plus a streamed answer
with three clickable citations and an external-versus-internal visual
distinction. Measure time to build, lines of code, and whether a consultant can
tell internal from external answers without being told. That last item is the
one that matters.

## Consequences

- Commits the team to a JavaScript toolchain, a build step and a second
  language alongside the Python backend.
- Dev C carries both the front end and the serving layer. If front-end work
  overruns, serving work is what slips.
- Requires a static-asset serving path and a CORS or same-origin decision in
  the deployment design.
- Fonts must be self-hosted, since the internal path makes no outbound requests
  and a LAN-only deployment cannot reach a CDN. Already handled in this
  scaffold; noted because it is easy to undo by accident.

## Interface

The front end consumes an HTTP surface and nothing else. It holds no knowledge
of the store, the embedding model, the reranker or the serving runtime. The
seam is the endpoint contract, which is not defined in this ADR and is not
defined in this codebase.

## Reversal

Cheap until the first page is built against a real endpoint. The scaffold is
presentational, so discarding it costs the scaffold and nothing downstream.
Expensive from Week 5, when the chat UI and citation rendering land. Decide
before Week 5 begins.

## Interactions

- **Row 16's backend half stays open.** This ADR covers the browser UI only.
- **Row 17, auth and session.** The role claim shape is assumed by
  `src/types/domain.ts` and the sidebar, but nothing is enforced. If the row
  settles on an identity provider, the login route changes and the shell does
  not.
- **Row 15, citation mechanism.** The `Citation` contract here assumes numbered
  markers resolving to a document, heading path and URL. If span-level
  attribution wins instead, that type and the citation components change.
- **Row 20, concurrency control.** Static assets keep the front end off the
  generation budget, but they do not solve queueing. Unaffected either way.
