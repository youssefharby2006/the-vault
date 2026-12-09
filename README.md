<div align="center">

<img src="docs/images/logo.png" alt="The Vault logo" width="160">

# The Vault

**An internal RAG knowledge assistant for a HubSpot consultancy.**<br>
Grounded, cited answers from the company's own knowledge, or an honest "not found".

<p>
<a href="https://github.com/OmarElgaafary/The-Vault/actions/workflows/cicd.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/OmarElgaafary/The-Vault/cicd.yml?branch=main&style=flat-square&label=CI&color=4B2E6B"></a>
<img alt="Python 3.13" src="https://img.shields.io/badge/Python-3.13-4B2E6B?style=flat-square">
<img alt="FastAPI and LangGraph" src="https://img.shields.io/badge/FastAPI-LangGraph-4B2E6B?style=flat-square">
<img alt="React 19" src="https://img.shields.io/badge/React-19-4B2E6B?style=flat-square">
<img alt="PostgreSQL 17 with pgvector" src="https://img.shields.io/badge/PostgreSQL-17%20%2B%20pgvector-4B2E6B?style=flat-square">
<img alt="Internal use only" src="https://img.shields.io/badge/Internal-use%20only-6B4E9B?style=flat-square">
<img alt="Status MVP" src="https://img.shields.io/badge/Status-MVP-6B4E9B?style=flat-square">
</p>

</div>

---

### Contents

| Section | What it answers |
|---|---|
| [What The Vault is](#what-the-vault-is) | What it does, what it refuses to do, the commands |
| [How it works](#how-it-works) | The stack, the answer path, what newcomers get wrong |
| [Project structure](#project-structure) | Where everything lives, annotated |
| [API guide](#api-guide) | Calling The Vault from another application |
| [Setup](#setup) | Environment files, local Docker, the VM, the ops commands |
| [Observability](#observability) | Prometheus, Grafana, and what has actually been measured |
| [Where to go next](#where-to-go-next) | The rest of the documentation |

---

## What The Vault is

A consultant asks a plain English question in the browser, or `/vault <question>`
in Slack, and gets an answer built only from evidence the system retrieved:
HubSpot's documentation corpus, and, through commands, the company's own ClickUp
and Notion work. Every claim carries a numbered citation that resolves to a real
document. When the internal corpus cannot support an answer, The Vault says so
and only then searches the public web, labelling what it found as external. When
nothing reliable exists, it says that instead of writing something plausible.

Client material is redacted before any model off the machine sees it. Everything
runs on one small VM on the company tailnet.

<div align="center">
<img src="docs/images/app-chat.png" alt="The Vault answering a question about HubSpot deal properties, with numbered citations and a source list" width="430">
<br><em>A grounded answer. Every source is labelled internal or external and resolves to its document.</em>
</div>

**What it is not.** Not public facing. Not a write path into any client's HubSpot
portal. No autonomous agents: every product flow is a fixed, auditable route
through a state machine, and no model chooses what happens next. No fine tuning:
prompting, retrieval quality and a larger model are the sanctioned levers.

<table>
<tr>
<td width="50%" align="center" valign="top">
<img src="docs/images/app-external.png" alt="An answer drawing on public web sources, each marked external" width="100%">
<br><em>The web fallback, reached only after internal evidence came up short. External sources stay visibly external.</em>
</td>
<td width="50%" align="center" valign="top">
<img src="docs/images/app-abstention.png" alt="The Vault refusing to answer a question the corpus cannot support" width="100%">
<br><em>Abstention is a shipped outcome, not a failure. An off-corpus question is refused rather than answered badly.</em>
</td>
</tr>
</table>

### Commands

A question with no leading command searches the HubSpot documentation. These
five commands read the company's own work instead, and take a separate path that
never reaches the planner, the web fallback, or an unsanitized model call.

| Command | Reads | Notes |
|---|---|---|
| `/docs [task or page] question` | Both internal document collections in one ranking | ClickUp and Notion together |
| `/clickup [task] question` | ClickUp task pages and their indexed uploads | Optionally narrowed to one task |
| `/notion [page] question` | Notion pages and their uploads | Optionally narrowed to one page |
| `/comments [task or page] question` | Discussion threads from both connectors | `/work` is still accepted as an alias |
| `/attachment [task] [link] question` | Files a task links to, opened and read live | Never indexed, always read fresh |

All five accept either one question or a bracketed list of questions, each
answered separately over one shared source list. Two further commands switch the
interface into a different mode: `/review-document` for a grounded review of
uploaded documents, and `/build-proposal` for the proposal builder.

<div align="center">
<img src="docs/images/app-proposal.png" alt="The proposal builder: a checklist of slots on the left, the drafted proposal and its evidence on the right" width="880">
<br><em>The proposal builder. Each drafted claim records what was checked, and against which sources.</em>
</div>

---

## How it works

| Component | Code | Talks to |
|---|---|---|
| Browser UI, React 19 | `frontend/src/` | The API, over HTTPS, with a session cookie and a CSRF header |
| Slack adapter, Socket Mode | `backend/src/slack_app/` | The API, with a service token. A separate process |
| API and composition root | `backend/src/api.py` | The graph, the reviewer and proposal services, Postgres |
| Answer graph, LangGraph | `backend/src/orchestration/` | Retrieval, the sanitization gate, Claude, Tavily |
| Sanitization gate | `backend/src/sanitize/`, `LLM/sanitizing_server.py` | Sits between client material and any model off the machine |
| PostgreSQL 17 with pgvector | `backend/src/db/` | Corpus, internal documents, comments, inventory, accounts, conversations |
| Ollama | Host service | Embeddings in the default setup, `qwen3-embedding:4b` |
| Background loops | `clickup/`, `notion/`, `refresh/` | The ClickUp gateway, the Notion API, the public web, Postgres |
| Claude Code CLI (off the machine) | `backend/src/claude/` | Plans, judges evidence, writes answers |
| Gemini API (off the machine) | `backend/src/gemini/` | Backup when a Claude call fails, only when a key is set |
| Tavily (off the machine) | `backend/src/tools/external_search.py` | Web search for the fallback |

### The answer path

```text
 Browser  ────────┐                        ┌──────── Slack  /vault
 session + CSRF   │                        │    service token
                  v                        v
        ┌──────────────────────────────────────────────┐
        │  FastAPI        backend/src/api.py           │  gate, command parse,
        │                                              │  conversation row
        └───────────────────────┬──────────────────────┘
                                v
        ┌──────────────────────────────────────────────┐
        │  LangGraph answer graph                      │  fixed routes,
        │  orchestration/graph.py                      │  no model decides them
        └────┬─────────────────┬──────────────────┬────┘
             v                 v                  v
        retrieval          Claude CLI       Tavily web search
   Postgres + pgvector    plan, judge,      only when internal
   + full text + RRF      write             evidence is missing
             │
             v
     Ollama embeddings, the sanitizer, and generation when configured

 SSE back to the caller:   stage  ->  sources  ->  token...  ->  done
```

1. **Embed the question** with `qwen3-embedding:4b` through Ollama, 2,560 dimensions.
2. **Plan.** One Claude call rewrites the question as standalone using history and produces search queries. Query expansion adds keywords for the keyword half.
3. **Dense search.** Cosine similarity over an HNSW index on `halfvec(2560)`.
4. **Keyword search.** `websearch_to_tsquery` with `ts_rank_cd` over a generated `tsvector` with a GIN index. This is cover density, not BM25.
5. **Fuse.** Weighted reciprocal rank fusion, dense 0.8, sparse 0.2, `rrf_k` 60. These are constructor defaults, not measured optima.
6. **Floor, corpus only.** Anything below `RETRIEVAL_MIN_SEMANTIC_SCORE` (0.52) on the raw cosine score is dropped, so a passage the corpus cannot support never reaches the writer.
7. **Evaluate.** One Claude call per query decides which chunks are usable and what is still missing. This, and not the floor, is the routing signal.
8. **Fall back, only if needed.** Missing information sends the question to Tavily, then to one Claude call that turns results into evidence labelled `external`.
9. **Write.** The numbered source list is emitted once, then tokens stream. With no usable evidence at all the model is never called and a fixed sentence is returned.

Full detail, stage by stage, in [vault-docs/architecture.md](vault-docs/architecture.md).

### Three things newcomers get wrong

1. **It runs on a Proxmox VM, not a Mac mini.** Production is Debian 13, 12 GB of RAM, 4 cores, no GPU, reachable only over the company tailnet. The PRD assumes a Mac mini M4 with 16 GB. The VM is what exists.
2. **Claude writes the answers, not a local model.** Management ruled on 2026-09-16 that `GENERATION_BACKEND=claude` is accepted, although the PRD still requires a fully on premise internal path. Ollama only embeds. `GENERATION_BACKEND=ollama` reverses it. See [CLAUDE.md](CLAUDE.md), Known conflicts 0.
3. **Plain questions are not sanitized; commands are.** Ruled 2026-09-16. The corpus half is public HubSpot documentation, and client work has its own commands, which do go through the gate. The split is convention rather than enforcement, and that residual risk is on record.

---

## Project structure

```text
The-Vault/
├── README.md                          # this file
├── CLAUDE.md                          # product brief: constraints, targets, rulings, open questions
├── The-Vault.md                       # technology-free restatement, architecture register, research protocol
├── DOCKER.md                          # the all-container development workflow
├── docker-compose.yml                 # development stack: postgres, backend, frontend, pgadmin
├── compose.server.yml                 # VM stack: postgres and ollama only, the API runs on the host
├── compose.observability.yml          # monitoring stack: prometheus and grafana, its own project
├── .env.example                       # development settings, one comment per variable
├── .env.server.example                # VM settings, read by both compose and systemd
│
├── backend/                           # Python 3.13, FastAPI, uv
│   ├── entrypoint.sh                  # migrate, load embeddings, then serve
│   ├── pyproject.toml                 # pinned dependencies; uv.lock and requirements.txt beside it
│   ├── src/
│   │   ├── api.py                     # every HTTP route, and the composition root
│   │   ├── config.py                  # models, backends and limits, read once at import
│   │   ├── timing.py                  # one VaultTiming line per measured operation
│   │   ├── logging_config.py          # console plus a rotating file, named packages only
│   │   ├── orchestration/             # the answer graph: graph.py, state.py, commands.py, nodes/
│   │   ├── claude/                    # the Claude Code CLI client, prompts, JSON parsing
│   │   ├── gemini/                    # the backup model, used when a Claude call fails
│   │   ├── LLM/                       # ModelServer protocol, Ollama, Claude, sanitizing and fake servers
│   │   ├── retrieve/                  # the hybrid retriever: cosine, full text, weighted RRF
│   │   ├── embed/                     # embedder interface and the Ollama implementation
│   │   ├── tools/                     # the two registered tools: internal search, Tavily web search
│   │   ├── generation/                # prompt builder and generation service, with the citation rules
│   │   ├── sanitize/                  # the gate: detectors, patterns, placeholders, restore, verify
│   │   ├── ingestion_pipeline/        # scrape, clean, chunk, embed, load, inventory, provenance
│   │   ├── hubspot_scraper/           # the scraper that built the documentation corpus
│   │   ├── clickup/                   # ClickUp connector, read through the read-only gateway mirror
│   │   ├── notion/                    # Notion connector, file for file the shape of clickup/
│   │   ├── refresh/                   # the weekend freshness sweep and the deletion policy
│   │   ├── attachments/               # the reference table and /attachment resolution
│   │   ├── documents/                 # every file-to-text extractor: pdf, docx, pptx, eml, text
│   │   ├── review/                    # the document reviewer graph
│   │   ├── proposal/                  # the proposal builder: slots, fact ledger, export
│   │   ├── auth/                      # accounts, sessions, CSRF, rate limits, the service token
│   │   ├── conversations/             # saved transcripts, scoped to the signed-in person
│   │   ├── webui/                     # serves frontend/dist on the API's own origin
│   │   ├── observability/             # the three Prometheus metric families and the listener
│   │   ├── slack_app/                 # the Slack Socket Mode adapter, run as its own process
│   │   ├── deployment/                # the startup preflight the deploy script runs
│   │   ├── knowledge_links/           # the HubSpot URL lists the scraper works from
│   │   └── db/                        # idempotent SQL schema, migrate.py, the embedding loader
│   ├── tests/                         # everything pytest collects
│   ├── bench/                         # measurement harnesses, run by hand: retrieval, detector recall
│   └── scripts/                       # one-off review scripts
│
├── frontend/                          # React 19, TypeScript 5.8, Vite 7, Tailwind 4
│   ├── vite.config.ts                 # proxies /api to VITE_API_TARGET in development
│   ├── public/                        # static assets. The web fonts are NOT committed
│   ├── docs/adr/                      # ADR-001, the front-end stack
│   └── src/
│       ├── pages/                     # route components; AskPage and ProposalPage are the real ones
│       ├── components/                # chat, layout, proposal, and the Radix-based primitives
│       ├── lib/                       # transport only: api.ts (the SSE client), commands.ts, auth/
│       ├── hooks/                     # use-auth, use-conversations, use-proposals, use-theme
│       ├── navigation/                # the nav configuration the router reads
│       ├── design/                    # cva recipes, the styling contracts
│       ├── styles/                    # tokens.css, the source of truth for every visual value
│       └── types/                     # typed contracts, no transport implied
│
├── ops/                               # everything that runs the VM
│   ├── bootstrap.sh                   # create /srv/vault once, idempotent
│   ├── deploy.sh                      # build a release beside the running one, health-gate, activate
│   ├── ci_deploy.py                   # what CI runs over Tailscale SSH to start deploy.sh
│   ├── ci-deploy-remote.sh            # the remote half of that
│   ├── backup.sh                      # verified pg_dump into shared/backups, retained 14 days
│   ├── health-monitor.sh              # poll /api/health, alert only on a transition
│   ├── clickup_ingest.sh              # the long ClickUp ingest in tmux: start, attach, status, stop
│   ├── vault-api.service              # the API under systemd, one worker, as user vault
│   ├── vault-slack.service            # the Slack adapter under systemd
│   ├── check_forge_gateway.py         # probe the read-only ClickUp mirror
│   ├── validate_forge_setup.py        # CI: the gateway configuration is coherent
│   ├── validate_units.py              # CI: the systemd units parse
│   ├── validate_dashboard.py          # CI: no dashboard panel names a metric nothing exports
│   ├── observability/                 # prometheus.yml, the dashboard, provisioning, node exporter
│   └── tests/                         # tests for the deploy scripts themselves
│
├── vault-docs/                        # the engineering documentation set. Start here
│   ├── architecture.md                # request lifecycle, layers, the rules that must not break
│   ├── development.md                 # where a change belongs, conventions, which tests to update
│   ├── operations.md                  # dependencies, health, logs, troubleshooting
│   ├── deployment.md                  # CI/CD, the VM, releases, rollback, backups
│   ├── configuration.md               # environment variables by subsystem
│   ├── known-limitations.md           # technical debt, gaps against the PRD, hazards
│   └── features/                      # one file per feature, fifteen of them
│
├── docs/                              # working documents, older than vault-docs in places
│   ├── adr/                           # decision records. Cite by slug: two numbers are used twice
│   ├── handover/                      # feature-inventory.md, the scan with code line references
│   ├── observability/                 # the monitoring design and its executive summary
│   ├── presentation/                  # manager-level walkthrough of the pipelines
│   ├── images/                        # the screenshots this README uses
│   └── fixtures/                      # sample payloads used by documentation and tests
│
├── prototypes/                        # superseded week-one work, kept for the record
│   ├── ingestion-spike/               # the first ingestion prototype. Nothing imports it
│   └── manual-checks/                 # scripts that print what one layer does, run by hand
│
└── .github/workflows/cicd.yml         # lint, types, build, pytest on pgvector, config checks, deploy
```

A finer map, feature by feature and with line references, is
[docs/handover/feature-inventory.md](docs/handover/feature-inventory.md).

---

## API guide

For an engineer on another company application. The API is served on
`127.0.0.1:8000` on the VM and published to one tailnet URL by `tailscale serve`,
so the base URL is `https://<vault-host>.<tailnet>.ts.net`; run
`tailscale serve status` on the VM to print the exact address. Locally it is
`http://localhost:8000`. Every path below is relative to that base.

**There are two separate authentication models.** Using the wrong one is the
most common integration mistake.

### Authentication

| Caller | Credential | Accepted on |
|---|---|---|
| A service, such as the Slack adapter | `Authorization: Bearer <token>`. The token is 32 to 256 characters; the API compares its SHA-256 hex digest against the contents of the file named by `VAULT_SLACK_TOKEN_HASH_FILE` | `/api/integrations/slack/*` only |
| A browser | An HttpOnly session cookie (`vault_session`) plus a double-submit CSRF header (`X-CSRF-Token`) on every state-changing request | Everything else that is gated |

Replacing or deleting the hash file revokes the service credential immediately.
The service credential creates no session and cannot reach the conversation or
proposal routes. It is required on both Slack routes even when browser
authentication is disabled.

**There is no general API key scheme today.** A new integration either uses the
service-token pattern above, which currently has exactly one named identity, or
signs in as a person. Adding a second service identity is a change to
`backend/src/auth/service_token.py`, not a configuration change.

### Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/api/integrations/slack/ask` | Service token | **The integration surface.** One question in, one complete answer out |
| `GET` | `/api/integrations/slack/status` | Service token | Four readiness fields, for a caller deciding whether to ask |
| `GET` | `/api/health` | None | Full readiness and configuration report |
| `POST` | `/api/ask` | Session + CSRF | The browser answer route, SSE by default. Internal, not an integration surface |
| `POST` | `/api/upload` | Session + CSRF | Parse one uploaded document to text. Internal |
| `POST` | `/api/review` | Session + CSRF | Grounded review of many uploaded documents, SSE. Internal |
| `POST` | `/api/proposal/start` | Session + CSRF | Open a proposal, optionally from an uploaded brief. Internal |
| `POST` | `/api/proposal/turn` | Session + CSRF | One answer in, the next questions out. Internal |
| `POST` | `/api/proposal/draft` | Session + CSRF | Draft one slot the consultant did not have. Internal |
| `POST` | `/api/proposal/plan` | Session + CSRF | What the proposal will say, and what is wrong with it. Internal |
| `POST` | `/api/proposal/generate` | Session + CSRF | Write the proposal section by section, SSE. Internal |
| `POST` | `/api/proposal/export` | Session + CSRF | Hand the proposal back as a file. Internal |
| `POST` | `/api/proposal/edit` | Session + CSRF | Read one editing instruction and say what it would do. Internal |
| `GET` | `/api/conversations` | Session | List the caller's conversations |
| `POST` | `/api/conversations` | Session + CSRF | Create one |
| `GET` | `/api/conversations/search` | Session | Search the caller's transcripts |
| `GET` | `/api/conversations/{id}` | Session | Read one. Someone else's answers 404, not 403 |
| `DELETE` | `/api/conversations/{id}` | Session + CSRF | Delete one. There is no rename and no message editing, deliberately |
| `POST` | `/api/auth/signup` | None, gated on a domain allowlist | Create an account. An empty allowlist refuses every signup |
| `POST` | `/api/auth/login` | None, rate limited | Sign in |
| `POST` | `/api/auth/logout` | Session | Revoke this session |
| `POST` | `/api/auth/logout-all` | Session | Revoke every session for the account |
| `GET` | `/api/auth/me` | Session | The signed-in person, including the role claim |
| `POST` | `/api/auth/change-password` | Session, rate limited | Change the password |
| `GET` | `/api/auth/policy` | None | The password rules, so a client can show them |
| `GET` | `/` and every non-API path | None | The built front end, with SPA fallback |

The conversation routes depend on `current_user` rather than `enforced_user`, so
they refuse an anonymous caller even when `AUTH_ENFORCE=0`.

### The integration endpoint

```bash
curl -sS -X POST "https://<vault-host>.<tailnet>.ts.net/api/integrations/slack/ask" \
  -H "Authorization: Bearer $VAULT_SERVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"question": "How do I set up a custom property on a deal?", "stream": false}'
```

The body is strictly validated. Only two keys are accepted:

| Field | Type | Required | Notes |
|---|---|---|---|
| `question` | string | Yes | The question as typed. Must be non-empty |
| `stream` | boolean | No | Must be `false` if present. Streaming is not offered on this route |

Any other key, or `stream: true`, is a 400:

```json
{ "error": { "code": "invalid_request",
             "message": "Slack accepts only question and stream=false." } }
```

A successful call returns the whole answer in one body:

```json
{
  "answer": "To set up a custom property on a deal ... [1] ... [2]",
  "latency_ms": { "retrieval": 1830, "generation": 24110, "total": 31240 },
  "sources": [
    { "id": 1, "title": "Create and edit properties", "source": "internal",
      "url": "https://knowledge.hubspot.com/properties/create-and-edit-properties" },
    { "id": 2, "title": "HubSpot's default deal properties", "source": "external",
      "url": "https://..." }
  ]
}
```

`sources` is the citation map: each `[n]` in `answer` is the `id` of the source
with that number. `latency_ms` carries the per-stage breakdown plus `total`.

Two behaviours to design for:

- **The five slash commands are refused on this route**, with an explanatory
  message, because ClickUp and Notion material stays on the machine and a Slack
  channel is not on it. A question beginning `/clickup`, `/notion`, `/docs`,
  `/comments` or `/attachment` comes back as an `invalid_request`.
- **Nothing is persisted.** There is no account behind a service call, so no
  conversation row is written and no history is carried between calls.

`GET /api/integrations/slack/status` returns the same data as `/api/health`
reduced to four fields, behind the same token:

```json
{ "status": "ok", "generation": true, "retriever_loaded": true, "graph_ready": true }
```

### Health

`GET /api/health` needs no authentication. Poll these fields:

| Field | Meaning |
|---|---|
| `status` | `ok` when the generation backend is healthy and the graph compiled, otherwise `degraded` |
| `generation` | Whether the configured backend is reachable. For Claude this runs `claude auth status`, so an expired login shows here |
| `graph_ready`, `retriever_loaded` | Startup wiring. Both false means every question will 503 |
| `auth_enforced` | Whether the answering routes are gated |
| `startup_error` | The exception string from startup, or `null` |

`degraded` is not the same as down: retrieval and the browser UI may still work
while generation cannot. Treat `status != "ok"` as "do not ask right now", and
`graph_ready: false` as "restart needed".

<details>
<summary>The full payload has more fields, all of them defined in operations.md</summary>

`generation_backend`, `backup_model`, `ollama`, `review_graph_ready`,
`review_generation_backend`, `clickup_sync`, `notion_sync`, `refresh_sweep`,
`signup_open`, `frontend`, `attachment_reader`, `attachment_clickup_client`,
`clickup_retriever_loaded`, `notion_retriever_loaded`, `docs_retriever_loaded`,
`comment_retriever_loaded`.

The sync and sweep fields report `running`, `enabled-but-stopped` or `disabled`.
`enabled-but-stopped` is the one worth alerting on: from the outside it looks
identical to `disabled`, and it means documents are quietly not arriving. Field
by field in
[vault-docs/operations.md](vault-docs/operations.md#health-and-readiness).

</details>

### The streaming contract

`POST /api/ask` streams Server-Sent Events by default (`text/event-stream`, with
`Cache-Control: no-cache` and `X-Accel-Buffering: no`, so an intermediate proxy
does not buffer the answer). Accepted body:

| Field | Type | Meaning |
|---|---|---|
| `question` | string, required | The question as typed, including any leading command |
| `stream` | boolean, default `true` | SSE when true, one JSON body when false |
| `conversation_id` | string, optional | Continue an existing conversation |
| `title` | string, optional | Title for a new conversation |
| `document` | object, optional | A parsed document the client holds and returns with each question |
| `response_profile` | `"slack"`, optional | Presentation rules only. Set by the Slack route, not by browsers |

Events arrive in this order:

| Event | Data | When |
|---|---|---|
| `conversation` | `{conversation_id, created}` | First, before any work |
| `title` | `{conversation_id, title}` | Once, only for a new conversation |
| `stage` | `{stage, message}` | Progress. On the plain path: `generating`, `external_unavailable`, `external_partial`, `backup_model`. `/attachment` also emits `reading` per file |
| `sources` | `{sources: [{id, title, source, url}]}` | Exactly once, before the first token, even when the list is empty |
| `token` | `{text}` | Many. Append in order |
| `done` | `{answer, latency_ms}` | Terminal. `answer` is the complete text |
| `error` | `{message, code}` | Terminal |

With `stream: false` the same work produces one JSON body carrying `answer`,
`latency_ms`, `sources` and the conversation fields.

Only `stage`, `sources` and `token` are forwarded from the graph to the client;
any other internal event is dropped, so a new node cannot accidentally leak
state to a caller.

### Errors

Two shapes exist, and which one you get depends on the route.

The answer routes use an envelope with a machine-readable code:

```json
{ "error": { "message": "A question is required.", "code": "invalid_request" } }
```

| Code | Status | Meaning |
|---|---|---|
| `invalid_request` | 400 | Missing or non-string question, a bad `stream` value, a rejected body key, a command a service may not use, a custom task id, or a link inside a question list |
| `service_unavailable` | 503 | The graph did not compile. Check `startup_error` on `/api/health` |
| `attachments_disabled` | 400 | `/attachment` is switched off on this deployment |
| `attachments_unavailable` | 400 | The reference table could not be read |
| `graph_failed` | 500 | Execution failed before an answer |
| `invalid_service_token` | 401 | Bad or missing bearer token, returned as an HTTPException detail |

The upload, review and proposal routes return a plain string instead
(`{"error": "Unsupported file type: .odt"}`), with 400 for a rejected request
and 422 for a file that parsed to nothing. That inconsistency is real; do not
write a client that assumes one shape for both families.

**Once streaming has begun the HTTP status is already 200**, so a failure
arrives as an SSE `error` event rather than as a status code. A client that only
checks the status code will treat a failed answer as a success.

### Limits and manners

- **Generation is serialized.** One small VM, one generation slot
  (`CLAUDE_MAX_CONCURRENCY=1` there). Concurrent callers queue; they do not
  error. The `claude_call` timing line splits the queue wait from the execution
  precisely because those are different problems.
- **Latency.** The PRD targets p95 under 15 seconds for an internal answer and
  under 40 seconds for one that searched the web. These are targets and have not
  been met in production: see [observed statistics](#observed-statistics). Set a
  client timeout in minutes, not seconds.
- **Poll, do not retry-storm.** Check `/api/health` or the Slack status route
  before asking again. A retry while an answer is queued adds load to the thing
  you are waiting for.
- **Uploads** are capped at 25 MB per file on `/api/upload`. The reviewer has its
  own ceilings (`REVIEW_MAX_FILES` 50, 25 MB per file, 100 MB per request).
- FastAPI's generated `/docs` and `/openapi.json` are **not** disabled. They are
  useful while integrating; whether they are reachable without a session has not
  been tested.

---

## Setup

The VM is the real deployment. Local Docker is for development.

### Prerequisites

| Need | Version | For |
|---|---|---|
| Docker and Docker Compose | current | Postgres, and the whole local stack |
| Ollama | current, on the host | Embeddings. It is not containerised in the local stack |
| Claude Code CLI | pinned, installed system-wide on the VM | Planning, evaluation, review and generation |
| Python | 3.13 or newer, with `uv` | Running the backend on the host |
| Node.js | 22, with npm | Building or serving the front end |

### Clone

```bash
git clone https://github.com/OmarElgaafary/The-Vault.git
cd The-Vault
```

`main` is the branch that deploys. On the VM, `/srv/vault/repo` tracks
`origin/main`, and CI deploys from it after both test jobs pass.

### The two environment files

Getting these confused is the most common setup failure.

| File | Copy to | Read by | Notes |
|---|---|---|---|
| `.env.example` | `.env` in the repo root | `docker compose`, and a host-run backend through `--env-file` | About 161 variables. The defaults work for local development |
| `.env.server.example` | `/srv/vault/.env.server` on the VM | **Both** `docker compose --env-file` **and** systemd through `EnvironmentFile=` | About 103 variables. Lives outside every release, so a deploy never overwrites it |

Four rules for `.env.server`, all of them the result of a real failure:

1. **systemd does not expand `${VARIABLES}`.** That is why `DATABASE_URL` is
   written out in full instead of being assembled from the `POSTGRES_*` values,
   and why the password therefore appears twice in the file. Change both or
   neither: `ops/deploy.sh` refuses to deploy when they disagree.
2. **Keep every value unquoted.** systemd treats quotes literally in some
   positions, and a quoted DSN will not connect.
3. **`chmod 600`**, owned by the service user. It holds every secret.
4. **LF line endings.** A carriage return ends up inside the database password
   and inside systemd `Environment=` values, and both fail obscurely.
   `.gitattributes` pins the example file to LF for this reason.

The variables a new deployment must actually set:

| Variable | Why |
|---|---|
| `DATABASE_URL`, `POSTGRES_PASSWORD` | Every store. Must agree with each other |
| `OLLAMA_HOST` | Embeddings. `http://host.docker.internal:11434` from a container |
| `CLAUDE_COMMAND` | An absolute path on the VM, deliberately not the one in a home directory, so an interactive auto-update cannot change what the service runs |
| `AUTH_ALLOWED_EMAIL_DOMAINS` | Who may sign up. Empty refuses every signup, which is what an unconfigured deployment should do |
| `AUTH_COOKIE_SECURE` | `1` behind HTTPS. `0` is for local development only |
| `SANITIZER_DETECTOR` | The VM requires `encoder`, and the deploy preflight refuses anything else |
| `SANITIZER_CLIENT_NAMES_FILE` | The client-name list. It is the only defence against a client named like a tool or an ordinary word |
| `VAULT_SLACK_TOKEN_HASH_FILE` | The service credential, if Slack or any other integration is used |
| `TAVILY_API_KEY` | The web fallback. Absent means it degrades and says so |
| `CLICKUP_SOURCE`, `VAULT_GATEWAY_URL`, `VAULT_GATEWAY_KEY` | Reading ClickUp through the read-only mirror. A gateway key pointed at the real ClickUp API is refused at startup |

Every other variable is documented in the example files themselves and grouped
by subsystem in
[vault-docs/configuration.md](vault-docs/configuration.md). Never commit a
filled-in copy: `.env`, `.env.server` and `backend/src/client_names.txt` are all
gitignored.

### Local, with Docker

```bash
ollama pull qwen3-embedding:4b      # 1. the embedding model, on the host
cp .env.example .env                # 2. configure
docker compose up -d                # 3. start the stack
```

| Service | Port | What it is |
|---|---|---|
| postgres | 5432 | PostgreSQL 17 with pgvector |
| backend | 8000 | FastAPI, and the built UI when one exists |
| frontend | 5173 | The Vite dev server |
| pgadmin | 5050 | Optional database GUI |

```bash
# 4. the corpus schema, once per fresh volume
docker exec -i vault-postgres psql -U vault -d vault_db < backend/src/db/chunks.sql

# 5. load the pre-embedded corpus, about 16,000 chunks
cd backend && uv run --no-project --with 'psycopg[binary]>=3.2' python -m src.db.load_embeddings

# 6. authenticate the Claude CLI. Planning runs first and unconditionally,
#    so a CLI that cannot authenticate fails every question before retrieval
docker compose exec backend claude auth login
docker compose exec backend claude auth status

# 7. allow your domain, then sign up. The first account becomes an administrator
echo 'AUTH_ALLOWED_EMAIL_DOMAINS=yourcompany.com' >> .env
docker compose restart backend
```

Then open <http://localhost:5173> and ask something. The backend applies
`inventory.sql`, `attachments.sql`, `auth.sql` and `conversations.sql` itself on
every start, and every file is idempotent.

There is no email in the product, so nothing is sent and nothing needs
confirming. A forgotten password is reset by an administrator:

```bash
docker compose exec -w /app/src backend python -m auth.reset_password person@yourcompany.com
```

Running one half on the host, the all-container workflow, and the Slack adapter
are covered in [DOCKER.md](DOCKER.md) and
[vault-docs/development.md](vault-docs/development.md).

### The VM

Production is a Proxmox VM (Debian 13, 12 GB RAM, 4 cores, no GPU) on the
company tailnet. Only Postgres and Ollama run in containers there; the API runs
on the host under systemd.

```
/srv/vault/repo/           the git clone, only ever used to produce releases
/srv/vault/releases/<sha>  one immutable export per deployed commit
/srv/vault/current         symlink to the live release
/srv/vault/shared/         state that must survive a deploy
/srv/vault/.env.server     secrets, mode 0600, never inside a release
```

| Unit or file | What it runs |
|---|---|
| `ops/vault-api.service` | uvicorn, one worker, as user `vault`, from `/srv/vault/current/backend` |
| `ops/vault-slack.service` | The Slack Socket Mode adapter |
| `compose.server.yml` | PostgreSQL and Ollama, both digest-pinned |

A release is built beside the running one: the new virtualenv is created, the
sanitizer weights are cached outside the release and proved to load with no
network, and the front end is built, all before anything is switched. A failure
there never touches production. Activation then applies migrations, moves the
`current` symlink, restarts the service and gates on `/api/health` for up to 30
attempts five seconds apart, restoring the previous release if health never
comes back. Three releases are kept.

**Only code rolls back, never the database.** A migration that has been applied
stays applied, so a schema change has to be backward compatible with the release
before it.

Users reach the API through `tailscale serve`, which maps one tailnet URL onto
`127.0.0.1:8000`. The backend serves the built front end on that same origin, so
the browser needs no CORS and every cross-site write is refused.

### The `ops/` commands

| Command | What it does |
|---|---|
| `bash ops/bootstrap.sh` | Creates the `/srv/vault` layout and the service user. Idempotent, run once |
| `bash ops/deploy.sh` | Deploys `origin/main`. Preflight, build, migrate, activate, health-gate |
| `bash ops/deploy.sh <git-ref>` | Deploys a specific ref |
| `bash ops/deploy.sh --rollback` | Goes back one release, reusing a virtualenv that already exists |
| `bash ops/backup.sh` | A custom-format `pg_dump`, then verified with `pg_restore --list` and a test restore. Run by `vault-backup.timer` |
| `bash ops/health-monitor.sh` | Reads `/api/health` and posts to `VAULT_ALERT_WEBHOOK` only on a transition. Run every five minutes. It exists for one failure in particular: an expired Claude login, where systemd stays green and every question fails |
| `ops/clickup_ingest.sh start` | Starts or resumes the full ClickUp ingest in a tmux session that outlives SSH. `--max-ingests 50` and other flags pass through |
| `ops/clickup_ingest.sh attach` | Watches a running ingest again. Ctrl-b then d to leave it |
| `ops/clickup_ingest.sh status` | How far it got, read from the checkpoint, from any shell |
| `ops/clickup_ingest.sh stop` | Asks it to stop after the current document |
| `ops/clickup_ingest.sh log` | Follows the detailed log |
| `ops/clickup_ingest.sh restart` | Discards the checkpoint and starts over |
| `python ops/check_forge_gateway.py` | Probes the read-only ClickUp mirror |
| `python ops/validate_forge_setup.py` | CI check: the gateway configuration is coherent |
| `python ops/validate_units.py` | CI check: the systemd units parse |
| `python ops/validate_dashboard.py` | CI check: no Grafana panel names a metric nothing exports |

Stopping the ingest, a dropped connection, a reboot or a crash all lose at most
the task in flight; `start` resumes from the checkpoint and everything is
hash-compared before it is written, so a resumed run never duplicates.

**One hazard worth reading before you run anything.** A `--full` ClickUp
backfill scoped by `CLICKUP_ALLOWED_LIST_IDS` is destructive: every indexed task
outside the allowlist falls out of scope and is pruned. It emptied 54 of 58
indexed documents on 2026-09-16. Scope a backfill by cursor, `--max-tasks` and
`--max-ingests` instead. Nothing is lost at source, because the mirror is read
only, but the failure is silent and fast.

Day-to-day operation, service by service, is
[docs/vm-operations-guide.md](docs/vm-operations-guide.md). The release and CI
design is [vault-docs/deployment.md](vault-docs/deployment.md).

---

## Observability

Prometheus scrapes two targets, Grafana draws one dashboard, and every listener
binds to loopback only.

| Component | Listens on | Role |
|---|---|---|
| Vault API and UI | `127.0.0.1:8000` | The application, published to the tailnet by `tailscale serve` |
| API metrics | `127.0.0.1:9101` | Answer counter, answer duration by outcome and route, stage durations, process stats |
| Node Exporter | `127.0.0.1:9100` | Guest-visible CPU, memory and filesystems |
| Prometheus | `127.0.0.1:9090` | Scrapes every 30 s, 10 s timeout. Retains up to 7 days or 5 GB |
| Grafana | `127.0.0.1:3000` | The dashboard, published over Tailscale HTTPS on 8443 |

Nothing here is exposed to the LAN. Grafana is reached through its tailnet URL;
Prometheus is reached through an SSH tunnel. Metrics are served on their own
socket rather than on an API route, so they stay reachable while the graph is
still warming and stop independently of it.

### Running it

`compose.observability.yml` is a **separate Compose project**
(`vault-observability`) with its own lifecycle. It does not follow an
application release, and deploying the API needs nothing here.

```bash
# define the shortcut once
vmon() { docker compose --env-file /srv/vault/.env.observability \
  -f /srv/vault/monitoring/compose.observability.yml "$@"; }

vmon config --quiet          # validate
vmon up -d --force-recreate  # start, picking up freshly exported config
vmon ps                      # status
vmon logs --tail=100 grafana # or prometheus; add -f to follow
vmon down                    # remove containers, keeping data
```

It refuses to start without two variables, both by design:
`GRAFANA_ROOT_URL` (the operator's Tailscale HTTPS URL) and
`GRAFANA_ADMIN_PASSWORD_FILE` (a file secret, never an inline password).
Anonymous access, sign-up, org creation, plugin preinstall, external snapshots
and unified alerting are all switched off. Data lives in
`/srv/vault/shared/observability`, so it survives `down`, `up` and a reboot.

Full VM procedure, including Node Exporter and publishing Grafana on the
tailnet, is [ops/observability/SETUP.md](ops/observability/SETUP.md). The
teaching walkthrough of how a metric becomes a panel is
[ops/observability/INTERN-GUIDE.md](ops/observability/INTERN-GUIDE.md).

### What Prometheus collects

Three metric families and nothing else, defined in
[backend/src/observability/metrics.py](backend/src/observability/metrics.py),
plus the process collector `prometheus_client` gets from the kernel for free.

| Metric | Type | Labels | The question it answers |
|---|---|---|---|
| `vault_answers_total` | Counter | `outcome` | Did the answer work? |
| `vault_answer_duration_seconds` | Histogram | `outcome`, `path` | How long did it take, on which route? |
| `vault_stage_duration_seconds` | Histogram | `stage`, `status` | Which part of the pipeline took that time, or failed? |
| `process_resident_memory_bytes` and friends | Gauge | none | What this one process is costing on a shared machine |

Every label is a closed set, because **each distinct label value is a stored
series forever**:

| Label | Values |
|---|---|
| `outcome` | `success`, `error`, `cancelled` |
| `path` | `internal`, `deep_search`, `local`, `unknown` |
| `status` | `ok`, `error`, `timeout`, `cancelled` |
| `stage` | `retrieval`, `embedding`, `claude_queue`, `claude_call`, `external_search`, `parse_document` |

No label ever carries a question, an answer, a document, a user or a trace id.
An unrecognised status is folded into `error` rather than minting a new series
from a typo at one call site.

Two details worth knowing:

- **The duration buckets have explicit edges at 15 and 40 seconds**, the PRD's
  two p95 targets, so the share of answers under target is an exact count rather
  than a value interpolated between bucket edges.
- **One `claude_call` record produces two stages**, `claude_queue` and
  `claude_call`, because on a machine that serialises generation "the model is
  slow" and "it was third in line" are different diagnoses. Its own `total_ms`
  is the sum of the two and would count the wait twice.

Adding a stage is one line in `STAGE_SOURCES`; `timing.add_observer` already
sees every timed operation. `METRICS_ENABLED=false` switches off collection and
serving together, so "metrics off" means nothing accumulates rather than
counters nobody can read.

### How it is displayed

One provisioned dashboard, **Vault lightweight monitoring**, defined in
[ops/observability/grafana/dashboards/vault-lightweight.json](ops/observability/grafana/dashboards/vault-lightweight.json).
Twelve panels in four rows:

| Row | Panels |
|---|---|
| Is it working | Scrape health (1 = reachable), Answers in the last 15 minutes, Answer rate |
| How well | Answer failure percentage, Average answer duration by route, p95 answer duration by route |
| Where the time goes | p95 stage duration, Stage failure percentage, API process memory |
| The machine | VM CPU used, VM RAM used, VM disk used |

<div align="center">
<img src="docs/images/grafana-dashboard.png" alt="The Vault lightweight monitoring dashboard in Grafana, showing scrape health, answer counts and rate, failure percentage, average and p95 answer duration, and VM CPU, RAM and disk usage" width="900">
<br><em>The dashboard on the VM, a 15-minute window, 2026-09-22.</em>
</div>

The instance in that screenshot is running an **earlier revision** of the
dashboard than the JSON in this repository: it renders nine panels, and its two
latency panels are titled without "by route" and plot one aggregate series
instead of one per route. Re-export the configuration and
`vmon up -d --force-recreate` to bring a VM up to the committed version.
`ops/validate_dashboard.py` runs in CI and fails when a panel names a metric
nothing exports, which is otherwise a silently empty panel.

### VM statistics and logs

Node Exporter supplies the bottom row: CPU from `node_cpu_seconds_total`, memory
from `node_memory_MemAvailable_bytes` against `MemTotal`, and disk from
`node_filesystem_avail_bytes`. **Treat these as guest-visible, not authoritative.**
An LXC guest shares a kernel, and LXCFS visibility and cgroup quotas can differ,
so before quoting them compare `node_memory_MemTotal_bytes` with `free -b`,
filesystem values with `df -B1`, and the CPU series with `/proc/stat` and the
guest's CPU allocation. CPU utilisation is averaged over visible cores and is
not normalised to a cgroup quota. The disk panel in the screenshot above is a
good example of why: it lists bind-mounted library paths alongside the real
filesystems.

Metrics say what is happening; the logs say what happened in one run. Both are
on the machine and stay there.

| Where | What |
|---|---|
| `journalctl -u vault-api.service -f` | The API under systemd |
| `LOG_DIR/vault.log` | A rotating file, 10 MB with five backups. `/app/logs` in the container |
| `vmon logs prometheus` / `grafana` | The monitoring containers, capped at 10 MB with three files each |

Three greppable prefixes carry the measurement:

```bash
grep VaultTiming backend/logs/vault.log | grep '"event":"claude_call"'
grep '"trace_id":"9f2ac1"' backend/logs/vault.log
```

`VaultTiming` is one JSON payload per measured operation, `VaultState` a state
snapshot after each node, and `VaultQuery` the per-query summary FR-29 asks for:
routing decision, answer origin, citation count and per-stage latency. Every
request carries a 12-character `trace_id`, and background indexing reuses the
question's id so the two can be joined.

**Nothing confidential is written.** No prompt, no question, no answer, no
document text, no file name, no client name, no exception message. Documents are
identified by content hash, sizes as counts of characters, failures by exception
class. FR-30 makes no exception for telemetry.

### Observed statistics

Every row says where and when it was measured. Nothing here is a vendor claim.

| What | Measured | Where and when |
|---|---|---|
| Corpus size | About 2,100 documents, 16,155 chunks | `hubspot_docs` in `document_chunks`, as primed 2026-09-01 |
| Whitespace variance in the corpus | 8,079 of 16,155 chunks carry a non-breaking space in a position where another render sends a normal one | Why the content hash folds whitespace class |
| Retrieval, recall@10 | **0.917** against a target of 0.85 | Development split of a 340-question model-written gold set, 2026-09-14 |
| Retrieval, nDCG@10 | **0.806** against a target of 0.70 | Same run. The sealed held-out split has not been run |
| Retrieval, MRR | 0.773 with query expansion, 0.768 without | Same run. Expansion changed no question's outcome |
| Query expansion cost | Median 9.2 s of retrieval time, against 12 ms without it | Same run. Kept on by ruling of 2026-09-14, cost accepted |
| Semantic floor calibration | 160 answerable questions scored 0.555 at the lowest; 12 unanswerable ones scored 0.433 at the highest. The floor sits at 0.52 | Against `hubspot_docs`, 2026-09-09, raised from 0.50 on 2026-09-14 |
| Sanitizer, original red-team set | **0 of 242** planted secrets leaked, from 48 before the fixes | 2026-09-14, on the set the fixes were tuned against |
| Sanitizer, independent red team | **0 of 124** cases leaked, 0 refused, 55 public words over-redacted | A final independent set with its own client list, 2026-09-16 |
| Sanitizer, cost per prompt | p50 0.10 s, p95 3.5 s | On an Intel Mac, not the VM, 2026-09-16 |
| ClickUp gateway page cost | About 16 s and 5 to 7 MB per 500-task page | Measured from the VM, 2026-09-22 |
| First full ClickUp ingest | 4,662 tasks, about 4,400 chunks, roughly **17 hours**, 92 percent of it embedding at 12.4 s a chunk | On the VM CPU, 2026-09-22 |
| Answer latency in production | Mean around 3 minutes, p95 around 5 minutes | Grafana, a 15-minute window on the VM, 2026-09-22 |
| Answer outcomes in that window | 9 success, 1 cancelled, 0 error. Failure percentage 0 | Same window |
| VM load in that window | CPU peaked near 80 percent, RAM near 55 percent, root filesystem near 35 percent | Same window, guest-visible values |
| Reload interruption | A reload during a background sweep went from 120 s to about 2.5 s once the loops took a stop event | 2026-09-13, development machine |
| Monitoring footprint | Prometheus capped at 768 MB and 0.75 CPU, Grafana at 384 MB and 0.5 CPU | `compose.observability.yml` |

Two things that table makes plain. **The latency targets are not met**: p95
around 5 minutes against a 15-second target, on a 4-core VM with no GPU where
Claude is reached over the network and generation is serialized. And **the
retrieval numbers are a floor, not a claim about real traffic**: a model writing
questions from an article shares its vocabulary, which flatters the keyword half,
and consultant-written questions plus the sealed held-out run are still owed.

Faithfulness, citation validity, correct abstention and fallback routing
accuracy have never been measured at all. They exist as targets in
[CLAUDE.md](CLAUDE.md) and nowhere else.

`compose.observability.yml` sets Prometheus retention to 7 days and 5 GB, while
[docs/observability/prometheus-grafana-executive-summary.md](docs/observability/prometheus-grafana-executive-summary.md)
recommends 15 days and 10 GB. The committed file is what runs; the difference is
unresolved and is flagged here rather than quietly averaged.

### What this monitoring does not tell you

- `up` confirms a successful scrape, not that a user can get an answer.
- Answer counts cover operations that entered the answer path, not login
  failures, not validation failures, and not every API feature.
- Monitoring runs on the same VM it measures, so it cannot independently report
  that the VM is down.
- If the metrics port cannot be bound, the API logs it at ERROR and **keeps
  answering without metrics**. Telemetry must not take down the thing it
  measures, and under `Restart=always` raising there would be a crash loop. It
  is not silent: the log says so and Prometheus shows the `vault` target down.
- There are no custom alerts, no recording rules, no dependency probes and no
  distributed tracing.

---

## Where to go next

| Document | Read it for |
|---|---|
| [vault-docs/](vault-docs/) | The engineering documentation set, checked against the code on 2026-09-22 |
| [vault-docs/architecture.md](vault-docs/architecture.md) | The request lifecycle, the layers, and the constraints that must not be broken |
| [vault-docs/development.md](vault-docs/development.md) | Where a change belongs, the conventions, which tests to update |
| [vault-docs/operations.md](vault-docs/operations.md) | Dependencies, health fields, logging, troubleshooting |
| [vault-docs/deployment.md](vault-docs/deployment.md) | CI/CD, releases, rollback, backups |
| [vault-docs/configuration.md](vault-docs/configuration.md) | Every environment variable that changes behaviour, by subsystem |
| [vault-docs/known-limitations.md](vault-docs/known-limitations.md) | Technical debt, gaps against the PRD, hazards, and where documents disagree with the code |
| [vault-docs/features/](vault-docs/features/) | One file per feature, fifteen of them, each with its own gaps section |
| [CLAUDE.md](CLAUDE.md) | The product brief: constraints, targets, rulings, open questions. Not an engineering guide, and parts of it are older than the code |
| [docs/handover/feature-inventory.md](docs/handover/feature-inventory.md) | The feature-by-feature scan, with code line references |
| [docs/vm-operations-guide.md](docs/vm-operations-guide.md) | Every service on the VM in plain language: start, stop, check, update |
| [docs/adr/](docs/adr/) | Decision records. Cite by slug: ADR-002 and ADR-004 are each used twice |
| [docs/retrieval-baseline-2026-09-14.md](docs/retrieval-baseline-2026-09-14.md) | The retrieval measurement and its threshold sweep |
| [docs/gateway-ingestion-runbook.md](docs/gateway-ingestion-runbook.md) | Running a full ClickUp gateway ingest |
| [docs/clickup-gateway-polling.md](docs/clickup-gateway-polling.md) | Keeping the ClickUp index current |
| [ops/observability/SETUP.md](ops/observability/SETUP.md) | Installing and operating the monitoring stack on the VM |
| [ops/observability/INTERN-GUIDE.md](ops/observability/INTERN-GUIDE.md) | How metrics reach a dashboard, and every query on it explained |
| [DOCKER.md](DOCKER.md) | The all-container development workflow |
| [backend/README.md](backend/README.md) | Working inside `backend/`, including the throwaway pgvector container |
| [backend/src/clickup/README.md](backend/src/clickup/README.md) | The ClickUp connector in detail |
| [frontend/README.md](frontend/README.md) | The front end, and the one manual font step before first run |

### Testing

Exactly what CI runs, from `.github/workflows/cicd.yml`. Backend, from the
repository root with `backend/.venv` active and `PYTHONPATH=backend/src`:

```bash
python -m ruff check --select E4,E7,E9,F backend/src backend/tests
python -m compileall -q backend/src backend/tests
python -m pytest backend/tests -q
```

Front end:

```bash
cd frontend
npm run lint        # eslint
npm run typecheck   # tsc --noEmit
npm run build       # tsc -b && vite build
```

Deployment and monitoring configuration:

```bash
docker compose config --quiet
python ops/validate_forge_setup.py
python ops/validate_units.py
python ops/validate_dashboard.py
python -m unittest discover -s ops/tests
```

Many backend tests need PostgreSQL with pgvector and skip themselves without it,
so a green local run proves less than CI does; `backend/README.md` has the
throwaway container recipe. `tests/test_clickup_stop.py` waits on real timers
and takes over 90 seconds on its own. There is no front-end test runner: lint,
types and build are the whole gate.
