# The browser UI on the tailnet, served by the API

> For the combined main application, use [VM integration testing](vm-integration-testing.md).
> It covers required login, service-token Slack authentication, schema setup,
> offline sanitizer provisioning, and the optional integration switches.
> The original setup details below describe the earlier deployment.

Date: 2026-09-13. Branch `serve-frontend`, based on `deploy-slack`.

An employee on the tailnet opens one URL, `https://vault.<tailnet>.ts.net`,
and gets the compiled React UI. Every question they type goes to `/api/ask`
on that same origin and streams back. Nothing else is hosted anywhere: no
Vercel, no second port, no second Serve mapping.

This supersedes the Vercel arrangement in
[the deployment plan, section 9](vm-mvp-deployment-plan.md#9-vercel-frontend-superseded-2026-09-13).

## 1. Shape

```text
Employee laptop (on the tailnet)
      |  https://vault.<tailnet>.ts.net/            one URL, one origin
      v
Tailscale Serve on the VM                           `tailscale serve --bg 8000`, unchanged
      |
      v
127.0.0.1:8000  vault-api.service (uvicorn, one worker)
      |-- /api/*     the API routes, exactly as before
      |-- /assets/*  the hashed bundle from frontend/dist, cached for good
      `-- anything   else: a file from frontend/dist if it exists, otherwise
                     the app shell (index.html) so React Router can route it
```

| Decision | Why |
|---|---|
| The API process serves the UI | One origin means no CORS, one Serve mapping, one unit to restart, and the UI can never point at the wrong API. The bundle is about 0.7 MB, static, and cached, so it costs the API nothing measurable. |
| Built per release by `ops/deploy.sh` | The UI is versioned with the API it talks to. A failed build fails before `current` moves, exactly like a failed `uv sync`. |
| Not Tailscale Serve's own file server | Serve can map a directory, but it cannot fall back to `index.html`, so a reload on `/ask?c=...` would 404. |
| Not a separate web server (nginx, Caddy) | A second process, config and port for a problem the API already solves in about a hundred lines. |

## 2. How it is served

`backend/src/webui/static_site.py` mounts `frontend/dist` at `/` after every
API route (`api.py`, last line). Rules, each covered by
`backend/tests/test_frontend_serving.py`:

| Request | Answer |
|---|---|
| `/`, `/ask`, `/ask?c=...`, any path whose last segment has no dot | the app shell, `Cache-Control: no-cache` |
| `/assets/<hash>.js` and other files that exist | the file; `assets/` is `immutable` for a year, the rest revalidate |
| a file that does not exist (`/assets/old.js`, `/fonts/x.woff2`) | 404, never the shell. A stale page asking for last release's bundle must fail visibly, not receive HTML |
| `/api/<anything unknown>` | the API's own JSON 404, never the shell |
| `POST` to a UI path | 405 |
| `../` outside `dist` | 404 |

The shell is sent with a Content Security Policy computed at startup from the
shell itself: scripts from this origin plus the SHA-256 of the one inline
theme script, `connect-src 'self'`, `frame-ancestors 'none'`,
`object-src 'none'`. So an injected script cannot run, and the page can talk
to this API and nothing else. `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` go with it.

Without a build (CI, the backend container, a backend-only checkout) the API
starts exactly as before, logs one warning, and `/api/health` reports
`"frontend": false`.

## 3. Requests are costly: what stops extra ones

Every `/api/ask` runs Claude several times and may run a web search. Four
things keep the count at one per question the person actually sends.

**One run per send, in the page.** `AskPage` refuses to start a request while
one is in flight, checked on a ref that is set synchronously. The composer's
disabled state was already there, but it only takes effect on the next render.
Measured in headless Edge against a counting fake graph, three Enter presses
and a click dispatched in one task:

| Build | POSTs to `/api/ask` | Graph runs |
|---|---|---|
| `deploy-slack` as it was | 4 | 4 |
| this branch | 1 | 1 |

The old page aborted each earlier request as the next one started. The
server cannot stop a Claude call already in flight, so three of those four
runs were paid for and thrown away.

**Nothing automatic.** The UI makes no request on load, polls nothing and
retries nothing. `checkHealth` exists and has no caller. The only requests
are a question, a document upload (parsing only, no model) and a review, each
started by a click or Enter. Measured: zero `/api` requests on load and none
in five idle seconds.

**No other site can spend a run.** Tailnet membership is the only gate, so
before this any page an employee opened could make their browser POST to the
Vault. A `text/plain` POST needs no CORS preflight, and `/api/ask` reads the
body as JSON whatever its type, so the run started even though the attacker
could not read the answer. `backend/src/webui/request_guard.py` now refuses
any write that a browser marks cross-site (`Sec-Fetch-Site`, which pages
cannot forge), or whose `Origin` names another host on older browsers, with a
403 before any route runs. Requests with neither header, such as curl, the Slack app and
the health monitor, are unaffected. Measured: a cross-site `fetch` from
another origin ran the graph zero times.

**CORS is off by default.** It was `*`. `CORS_ALLOWED_ORIGINS` lists any UI
hosted on another origin, comma-separated; empty means no CORS headers at all.

## 4. Deploying

Nothing new to install: Node 22 and npm are already required by the plan,
section 3. `ops/deploy.sh` now:

1. refuses to run without `npm`;
2. after `uv sync`, runs `npm ci` and `npm run build` inside the new release,
   with `VITE_APP_VERSION` set to the commit, then deletes `node_modules`;
3. refuses the release if `frontend/dist/index.html` is missing;
4. health-gates on `.status == "ok" and .frontend != false`. The
   `!= false` form lets a rollback onto a release from before this change pass.

The Serve mapping does not change. After the first deploy of this branch:

```bash
curl -fsS http://127.0.0.1:8000/api/health | jq '{status, frontend}'
curl -fsS -o /dev/null -w '%{http_code} %{content_type}\n' http://127.0.0.1:8000/ask
curl -sI https://vault.<tailnet>.ts.net/ | grep -i content-security-policy
# A cross-site write is refused before it costs anything (expect 403):
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/api/ask \
  -H 'Origin: https://evil.example' -H 'Sec-Fetch-Site: cross-site' \
  -H 'content-type: text/plain' -d '{"question":"x"}'
```

Then open `https://vault.<tailnet>.ts.net` from a laptop on the tailnet and
ask a question.

## 5. Running it locally

```powershell
Set-Location frontend
npm ci
npm run build
Set-Location ..\backend
.\.venv\Scripts\Activate.ps1
python -m uvicorn api:app --host 127.0.0.1 --port 8000 --app-dir src --env-file ../.env
```

Open `http://localhost:8000`. `npm run dev` on port 5173 still works for
frontend work, through the Vite proxy; the guard accepts it because the
browser marks those requests same-origin.

| Variable | Default | Purpose |
|---|---|---|
| `FRONTEND_DIST_DIR` | `<repo>/frontend/dist` | where the built UI is read from |
| `CORS_ALLOWED_ORIGINS` | empty | origins allowed to call the API from another origin |

## 6. Sure, assumed, open

**Sure.** The UI and API are served from one origin by one process. A
same-tick burst of sends makes one request (four before). The page makes no
request on its own. A cross-site POST is refused before the graph runs. All
of this was measured on the Windows development machine in headless Edge,
plus one real question end to end through Claude, Ollama and Postgres.

**Assumed.** Tailscale Serve forwards `Sec-Fetch-Site` and `Origin` unchanged
and keeps `Host` (it also sends `X-Forwarded-Host`, which the guard accepts).
This is standard reverse-proxy behaviour, but it has not been checked on the VM; the
`curl` lines in section 4 check it.

**Open.** The earlier deployment had no login, so tailnet membership remains the
authentication. That is unchanged from the plan, section 8. Switching
conversation or leaving the page mid-answer still cancels that answer; the
server stops its current Claude call on disconnect, so the cost is bounded,
but the partial spend is lost. Keeping an in-flight answer across navigation
would need the request lifted out of `AskPage`, which is a larger change.
