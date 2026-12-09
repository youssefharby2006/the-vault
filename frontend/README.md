# The Vault | Front end

The browser interface for The Vault: chat with commands, the document reviewer
and the proposal builder. React 19, React Router 7, Vite 7, TypeScript 5.8,
Tailwind 4 with Radix primitives.

Feature documentation is in
[vault-docs/features/web-frontend.md](../vault-docs/features/web-frontend.md).
This file covers running the front end and the design-system rules that keep it
coherent.

## Run it

```bash
npm ci
npm run dev        # http://localhost:5173
npm run lint
npm run typecheck
npm run build
npm run format
```

The dev server proxies `/api` to `VITE_API_TARGET`, default
`http://localhost:8000`. In production the backend serves the built output from
`frontend/dist` on its own origin, so there is no proxy and no CORS.

There is no test runner. Lint, types and build are the whole gate, and they are
what CI runs.

Routes worth opening first: `/ask` (the product), `/design` (the living
design-system reference, rendering the real tokens and components).

### One manual step before first run

Font files are not committed. Drop these two into `public/fonts`:

```
public/fonts/InterVariable.woff2
public/fonts/JetBrainsMono.woff2
```

They are self-hosted rather than loaded from a CDN because the internal path
must make no outbound requests and a LAN-only deployment cannot reach one.
Until the files are present the interface falls back to system sans and mono,
which is legible but not the intended typography.

## Structure

```
src/
  assets/brand/       VaultMark, VaultLogo. Vector, colour-inheriting.
  components/
    ui/               shadcn/ui primitives, rewired to our own recipes
    layout/           AppShell, Sidebar, Topbar, MobileNav, PageHeader, PageContainer
    chat/             ChatMessage, MessageComposer, ReviewProgress, ReviewResult
    proposal/         ProposalChecklist, ProposalDocument, ProposalEditor, ProposalPlanView
    auth/             AuthLayout, RequireAuth, form fields
    common/           Surface, ProvenanceBadge, EmptyState, ErrorState, MetricTile
  design/
    tokens.ts         typed mirror, resolves CSS vars at runtime
    variants.ts       cva recipes, the styling contracts
  hooks/              auth, conversations, proposals, theme, media query, sidebar, hotkeys
  lib/
    api.ts            the SSE client for /api/ask, upload, health
    commands.ts       the browser copy of the backend command shapes
    auth/, conversations/, proposals/   transport per area
  navigation/
    nav.config.ts     one declaration, several consumers
  pages/              route components; several are still placeholders
  router.tsx          routes built from nav.config, wrapped in RequireAuth
  styles/
    tokens.css        THE source of truth for every visual value
    globals.css       Tailwind bridge, base layer, utilities
  types/domain.ts     typed contracts, no transport implied
```

## The rules that keep this coherent

**Tokens are the source of truth.** `src/styles/tokens.css` holds every colour,
radius, duration, shadow and layout constant. `globals.css` exposes them to
Tailwind through `@theme inline`, so a token edit propagates to utilities,
primitives and raw CSS at once. A hard-coded hex in a component is a
design-system bypass, and ESLint fails the build on one.

**Semantic names only in feature code.** `bg-surface-raised`, not
`bg-neutral-900`. The primitive ramp exists so a semantic token can be
re-pointed in one edit; reaching past the semantic layer defeats that.

**Variants live in `design/variants.ts`.** A component composes a recipe. It
does not invent its own padding, radius or colour. New treatment means a new
variant, which every consumer then inherits.

**Transport lives in `lib/`.** A component does not call `fetch`. Domain types
live in `types/domain.ts` and say nothing about transport.

**The backend owns the command grammar.** `lib/commands.ts` mirrors
`backend/src/orchestration/commands.py` so the composer can build a command by
form. The backend parser is the authority; the two change together.

**Navigation is declared once.** Add a destination to `nav.config.ts` and the
router and the sidebar both pick it up. A route in the router but not in the
config is a bug, and so is the reverse.

**Dark is the default, not a theme.** It is set on `:root` and resolved
synchronously in `index.html` before first paint. Light exists and works, but
dark is the case that gets the design attention.

## Provenance is a first-class visual system

This is the one place the design system spends its boldness, and it comes from
the requirements rather than from taste. An externally sourced answer must be
visually distinct from an internal one, conflicting sources must be surfaced
rather than silently resolved, and "no reliable answer found" must read as a
deliberate outcome rather than an error.

So provenance is a token family, not a badge style: `internal`, `external`,
`withheld` and `contested` each own a foreground, a wash and a border, wired
through `badgeVariants` and the `surface-*` utilities. A panel, a badge and a
table row therefore agree with each other automatically, and the distinction
holds at a glance from across a meeting room, which is the actual requirement.
`ProvenanceBadge` is the single place the mapping is expressed, including the
copy, so it cannot drift between pages built by different people.

Citations follow the same principle. `ChatMessage.tsx` replaces each `[n]` in
the answer with a chip resolved against the `sources` list, grouped by
document, held back until the answer has finished arriving. A citation with no
reachable address still renders: an uploaded document has no URL and is still a
citation.

## Accessibility floor

Not optional and not a later pass:

- one focus treatment, keyboard-only, applied by every interactive recipe and
  never removed
- a skip link on every page
- `prefers-reduced-motion` honoured, plus an in-app override on `data-motion`
- the collapsed rail moves labels into tooltips and `sr-only` text rather than
  discarding them
- the responsive breakpoint at `lg` swaps the persistent rail for a
  focus-trapped sheet, sharing one navigation implementation

## State of the pages

`/ask`, `/build-proposal`, `/about`, `/design`, `/login` and `/signup` are
real. The remaining nav entries (`/history`, `/reports`, `/sources`,
`/documents`, `/gaps`, `/activity`, `/trust`, `/settings`) are placeholders
reachable by URL.

Conversations are persisted on the server. Proposals and review checklists live
in the browser's `localStorage`, so they do not move between browsers and are
lost if the browser is cleared.

## The architecture decision behind this stack

Register row 16 (API and UI) is settled in practice: a React front end against
a FastAPI backend streaming over SSE.
[frontend/docs/adr/ADR-001-frontend-stack.md](docs/adr/ADR-001-frontend-stack.md)
records the choice and is still marked PROPOSED; it should move to ACCEPTED.
