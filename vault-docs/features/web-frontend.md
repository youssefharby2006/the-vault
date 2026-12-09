# Web front end

Tier 1. Built. The consultant's whole interface: chat, commands, document
review and the proposal builder.

Code: `frontend/src/`.

## Stack

React 19, React Router 7, Vite 7, TypeScript 5.8, Tailwind 4 with Radix
primitives, `react-markdown` with `remark-gfm`. No state library. No front-end
test runner: the checks are lint, types and build.

```bash
cd frontend
npm ci
npm run dev        # http://localhost:5173
npm run lint
npm run typecheck
npm run build
npm run format
```

`vite.config.ts` proxies `/api` to `VITE_API_TARGET` (default
`http://localhost:8000`), binds to all interfaces so the dev build is reachable
on the LAN, and switches the file watcher to polling when `VITE_USE_POLLING` is
set, which Compose does because an edit on a Windows host fires no inotify
event inside the container.

Production serves the built output from the backend instead, on one origin.

## Layout

| Path | What it holds |
|---|---|
| `src/pages/` | Route components. `AskPage.tsx` and `ProposalPage.tsx` are the real ones |
| `src/pages/auth/` | Sign in and sign up |
| `src/components/chat/` | Message rendering, the composer, attachment popover, review progress and result |
| `src/components/layout/` | App shell, sidebar, topbar, account menu, search palette |
| `src/components/ui/` | Radix-based primitives |
| `src/components/proposal/` | Checklist, document view, editor, plan view |
| `src/lib/` | Transport only: `api.ts`, `commands.ts`, `auth/`, `conversations/`, `proposals/`, `review-api.ts`, `proposal-api.ts` |
| `src/hooks/` | `use-auth`, `use-conversations`, `use-proposals`, `use-theme`, and small utilities |
| `src/types/domain.ts` | Typed contracts, no transport implied |
| `src/styles/tokens.css` | The source of truth for every visual value |
| `src/design/variants.ts` | cva recipes, the styling contracts |
| `src/navigation/` | Nav and sidebar configuration, which the router reads |

## Routes

`src/router.tsx` builds routes from `src/navigation/nav.config.ts`. `/login`
and `/signup` sit outside the authenticated tree; everything else is wrapped in
`RequireAuth` and the `AppShell`.

Real pages: `/ask`, `/build-proposal`, `/about`, `/design` (the living design
system reference), `/login`, `/signup`. The remaining nav entries (`/history`,
`/reports`, `/sources`, `/documents`, `/gaps`, `/activity`, `/trust`,
`/settings`) are placeholders reachable by URL.

## Streaming

`askQuestion` in `src/lib/api.ts` reads the SSE stream with `fetch` and a
`ReadableStream`, not `EventSource`, because the request is a POST with a
session cookie and a CSRF header. `parseSseEvent` handles `stage`,
`conversation`, `title`, `sources`, `token`, `done` and `error`. Tokens append
into the visible message; the completed message and its sources are written to
the conversation store.

## Citations

`ChatMessage.tsx` renders the answer as Markdown and replaces each `[n]` with a
citation chip, matched against the `sources` list by marker. Sources are
grouped by document, so several markers from one document render as one entry.
The source list is held back while the answer is still streaming, because a
citation list on a half-arrived answer is misleading. A citation whose URL is
not a safe HTTP address still renders, without a link: an uploaded document has
no address but is still a citation. A marker that matches no source renders as
plain text, because nothing validates markers server-side.

## The command composer

`src/lib/commands.ts` is the browser copy of
`backend/src/orchestration/commands.py`. It knows the five corpus commands
(`/docs`, `/comments`, `/clickup`, `/notion`, `/attachment`, plus the `/work`
and `/attachments` aliases) and the two mode commands (`/review-document`, also
spelled `/review`, and `/build-proposal`). `buildCommandText` assembles the
same text a person could type by hand, from the form the composer shows.

**The backend parser is the authority.** These two files must change together.

## Storage

Conversations live on the server. Proposals and review checklists live in the
browser's `localStorage` under keys in `src/lib/config.ts`, so they do not move
between browsers and are lost if the browser is cleared.

## Design system

Every visual value comes from `src/styles/tokens.css` through
`src/design/variants.ts`. ESLint fails a literal hex colour in a component, by
a `no-restricted-syntax` rule, because a hex in a component is a design-system
bypass. Light and dark are both token sets; `use-theme` resolves the theme, and
`index.html` runs one inline script before first paint so there is no flash.

## Watch out

- **Web fonts are not committed.** Drop the two files into `public/fonts`
  before first run or the interface falls back to system fonts. See
  `frontend/README.md`.
- `npm run lint` reports a few `react-refresh` warnings and no errors. The
  script sets no `--max-warnings`, so they do not fail CI.
- There are no component or end-to-end tests.
