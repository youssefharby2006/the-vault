# The Vault: feature inventory

Written for the company engineers taking over The Vault, and for the interns
writing the handover documents. It lists every feature that matters, ranks
them, and points at the code that implements each one. Each feature then gets
one Markdown file holding all of its documentation, written in the format
chosen from the [three candidates](templates/README.md), in the order given in
section 8.

| | |
|---|---|
| Snapshot | 2026-09-22 |
| Code | branch `gateway-connector` at `adce373`, which is `main` at `8a12f92` plus three commits that ingest the ClickUp gateway corpus by category |
| Code references | `path:line` at `adce373`. Paths under `backend/src/` are written without that prefix |
| How it was made | Every backend package, the front end, `ops/` and CI were read by six parallel scans. The claims in section 7.1 were then re-checked against the code by hand |

## 0. How to read this

**Tiers.**

| Tier | Meaning |
|---|---|
| 1 essential | The product cannot answer a trustworthy question without it. |
| 2 important | A capability users see, or the machinery that keeps the product running. |
| 3 supporting | Tooling, measurement, and code that exists but nothing depends on. |

**Status words** are defined in the [documentation standard](templates/README.md#status-words):
`built`, `partial`, `disabled-by-default`, `experimental`, `deprecated`.

**"Feature file"** is the one Markdown file, in `docs/handover/features/`, that
will hold everything about that feature: use cases, user guide, API guide,
internals, configuration, operations and risks.

## 1. The system at a glance

A consultant asks a question in the browser or in Slack. The API retrieves
passages from a Postgres and pgvector index, Claude judges and writes, and the
answer streams back with numbered citations. Background loops keep the index
fed from the HubSpot documentation, ClickUp (through a read-only gateway) and
Notion. Anything built from client material passes a sanitization gate before
it reaches Claude.

Answer flow: `browser or Slack → FastAPI → answer graph → retrieval in Postgres
→ Claude writes → stream back with citations`.

Everything below runs on one Proxmox VM (Debian 13, 12 GB RAM, 4 cores, no
GPU) reachable only over the company tailnet, except the last three rows.

| Component | Code | Talks to |
|---|---|---|
| Browser UI, React | `frontend/src/` | the API, over HTTPS with a session cookie and CSRF header |
| Slack bot, Socket Mode | `backend/src/slack_app/` | the API, with a service token |
| API and composition root | `backend/src/api.py` | the graph, the reviewer and proposal services, Postgres |
| Answer graph | `backend/src/orchestration/` | retrieval, the sanitization gate, Claude, Tavily |
| Sanitization gate | `backend/src/sanitize/`, `LLM/sanitizing_server.py` | sits between client material and Claude |
| Postgres 17 with pgvector | `backend/src/db/` | corpus, internal documents, comments, accounts, conversations |
| Ollama | host service | embeddings only, `qwen3-embedding:4b` |
| Background loops | `clickup/`, `notion/`, `refresh/` | the ClickUp gateway, the Notion API, the public web, Postgres |
| Claude Code CLI (off the machine) | `backend/src/claude/` | plans, judges, writes answers |
| Gemini API (off the machine) | `backend/src/gemini/` | backup when Claude fails, only when a key is set |
| Tavily (off the machine) | `backend/src/tools/external_search.py` | web search for the fallback |

Three facts a newcomer usually gets wrong:

1. **It runs on a VM, not the Mac mini.** The PRD targets a Mac mini M4 with
   16 GB. Production is a Proxmox VM with 12 GB and no GPU, reached only over
   the company tailnet (`compose.server.yml:1-2`, `docs/vm-mvp-deployment-plan.md`).
2. **Claude writes the answers, not a local model.** Management ruled on
   2026-09-16 that generation through Claude is accepted, although the PRD
   still says fully on-premise (CLAUDE.md, Known conflicts 0). Ollama only
   embeds. Claude is called as the Claude Code CLI in a subprocess
   (`claude/process_manager.py:43`), not through the API, and no `--model`
   flag is passed, so the model is whatever the CLI login defaults to.
3. **Plain questions are not sanitized, commands are.** A plain question, its
   history and any uploaded file go to Claude as typed (ruled 2026-09-16).
   `/clickup`, `/notion`, `/docs`, `/comments` and `/attachment` go through the
   sanitization gate. Section 6.1 has the full table.

## 2. Feature index

| # | Feature | Tier | Status | Entry point | Core code | Feature file |
|---|---|---|---|---|---|---|
| F1 | RAG question answering | 1 | `built` | `/ask` page, `POST /api/ask` | `orchestration/`, `retrieve/`, `generation/` | `question-answering.md` |
| F2 | AI orchestration and model backends | 1 | `built` | graph compiled at startup | `orchestration/graph.py`, `claude/`, `gemini/`, `LLM/` | `ai-orchestration.md` |
| F3 | Corpus ingestion and database | 1 | `partial` | CLIs, `entrypoint.sh` | `hubspot_scraper/`, `ingestion_pipeline/`, `db/` | `corpus-ingestion.md` |
| F4 | Internal sources: ClickUp and Notion | 1 | `disabled-by-default` | background polls; `/clickup` `/notion` `/docs` `/comments` | `clickup/`, `notion/`, local-path nodes | `internal-sources.md` |
| F5 | Sanitization gate | 1 | `built` | wraps outbound model calls | `sanitize/`, `LLM/sanitizing_server.py` | `sanitization-gate.md` |
| F6 | Accounts, sessions, saved conversations | 1 | `built` | `/login`, `/api/auth/*`, `/api/conversations` | `auth/`, `conversations/`, `webui/` | `accounts-and-conversations.md` |
| F7 | Browser front end | 1 | `built` | `https://vault.<tailnet>.ts.net` | `frontend/src/` | `web-frontend.md` |
| F8 | `/attachment` and the reference table | 2 | `built`, off on the VM | chat command | `attachments/`, attachment nodes | `attachment-command.md` |
| F9 | Document reviewer | 2 | `partial` against FR-17 to FR-21 | `/review-document` | `review/` | `document-reviewer.md` |
| F10 | Proposal builder | 2 | `built`, never run end to end live | `/build-proposal` | `proposal/` | `proposal-builder.md` |
| F11 | Slack app | 2 | `built` | `/vault` in Slack | `slack_app/`, `auth/service_token.py` | `slack-app.md` |
| F12 | Weekend freshness sweep | 2 | `disabled-by-default` | background loop, `python -m src.refresh` | `refresh/` | `weekend-refresh.md` |
| F13 | Deployment, CI/CD, backups, health | 2 | `built` | merge to `main` | `ops/`, `.github/workflows/cicd.yml`, compose files | `deployment-and-operations.md` |
| F14 | Retrieval evaluation harness | 3 | `built` | CLI | `backend/bench/retrieval_eval.py` | `retrieval-evaluation.md` |
| F15 | Observability | 3 | `partial` | `/api/health`, log lines | `timing.py`, `logging_config.py`, `orchestration/state_logging.py` | `observability.md` |
| F16 | Superseded prototypes | 3 | `deprecated` | none | `prototypes/` | none: each folder has its own README |

## 3. Tier 1 features

### F1. RAG question answering

**What it does.** A consultant types a plain question. The Vault retrieves
passages from the HubSpot documentation corpus, has Claude judge which ones
are usable, searches the web only when something is missing, and streams an
answer with numbered citations. With no usable evidence it returns a fixed
"not found" answer and never calls the model (FR-1 to FR-9).

**How a plain question flows.** The graph's own paths are listed under F2.

1. **Gate and parse.** `POST /api/ask` (`api.py:795`) calls `_answer`
   (`api.py:809`), which requires a session through `auth_deps.enforced_user`.
   `parse_command` (`orchestration/commands.py:98`) finds no command, so the
   source is `documents`. The last six corpus turns load as history
   (`api.py:969-977`).
2. **Plan.** `PlanNode` asks Claude to rewrite the question in context and
   write search queries: `ClaudeService.plan` (`claude/service.py:19`) with
   `build_planner_prompt` (`claude/prompts.py:6`).
3. **Retrieve.** One search per planned query, top 5, three at a time
   (`orchestration/nodes/internal_search.py:6`), through
   `HybridRetriever.retrieve` (`retrieve/hybrid_retriever.py:483`):
   - the query is embedded with `qwen3-embedding:4b` on Ollama, with the Qwen
     instruct prefix (`:280`);
   - Claude expands the query into keywords, for the keyword side only (`:339`);
   - dense pgvector cosine search and Postgres full-text search
     (`websearch_to_tsquery`, `ts_rank_cd`; not BM25) each return 30 candidates;
   - weighted reciprocal rank fusion, 0.8 dense and 0.2 keyword, k = 60 (`:452`);
   - a semantic floor of 0.52 drops passages the corpus cannot support
     (`:46`, corpus only, `RETRIEVAL_MIN_SEMANTIC_SCORE`);
   - at most two chunks per document (`_spread_across_documents`, `:591`).
4. **Judge.** `EvaluateInternalNode` (`orchestration/nodes/evaluate_internal.py:8`)
   sends each query's chunks to Claude, which returns the usable ones and what
   is missing. This is the FR-9 routing signal. The score floor is not.
5. **Web fallback, only if something is missing.** Tavily search, four results
   per missing item (`tools/external_search.py:11`), then Claude reviews the
   results into evidence labelled external
   (`orchestration/nodes/review_external.py:10`). No `TAVILY_API_KEY`, or a
   failed search, degrades to an internal-only answer with a `stage` event.
6. **Write.** `FinalStreamNode` (`orchestration/nodes/final_stream.py:12`) emits
   the source list once, then streams tokens from `GenerationService` with the
   prompt from `generation/prompt_builder.py:62`. The model cites `[n]` inline.
7. **After the answer.** The turn is stored (F6). Web pages behind an external
   answer are fetched and indexed in the background into `document_chunks`,
   collection `external_evidence` (`api.py:1297`,
   `ingestion_pipeline/service.py:328`).

**Streamed events** (formatted by `_sse`, `api.py:2039`; parsed by
`frontend/src/lib/api.ts:194`):

| Event | Payload |
|---|---|
| `conversation` | `{conversation_id, created}`, first |
| `title` | generated title for a new conversation |
| `stage` | `{stage, message}`: `generating`, `reading`, `external_unavailable`, `external_partial`, `backup_model` |
| `sources` | `[{id, title, source, url, source_pipeline?}]`, once |
| `token` | `{text}` |
| `done` | `{answer, latency_ms}`, terminal |
| `error` | `{message, code}`, terminal |

**Measured.** Retrieval only, on the development split of a model-written gold
set, 2026-09-14: recall@10 0.917 and nDCG@10 0.806, against targets of 0.85
and 0.70 (`docs/retrieval-baseline-2026-09-14.md`). The sealed held-out run,
answer faithfulness, citation validity, abstention, routing accuracy and
latency on the VM have **not** been measured.

**Watch out.**
- No reranker, by decision on 2026-09-14. FR-8 asks for a toggleable one.
- Nothing on the server checks that each `[n]` the model writes matches a
  supplied source. The browser matches markers to sources when it renders
  them (`frontend/src/components/chat/ChatMessage.tsx:118`), and nothing
  measures citation validity.
- The planner and the evaluator do not degrade. A Claude CLI failure, or bad
  JSON twice, fails the whole question.
- Plain-path sources are listed per passage, so one document can appear twice.
  Command answers list them per document.

### F2. AI orchestration and model backends

**What it does.** A fixed LangGraph state machine decides, from the command
the person typed and never from a model's choice, which path a question takes
(FR-16). A small set of adapters decides which model does each job.

Twelve nodes and three routes. The path a question takes:

| Question | Path through the graph |
|---|---|
| Plain question | `plan → internal_search → evaluate_internal → collect_missing → final_stream` |
| Plain question, evidence missing | as above, but `collect_missing → external_search → external_review → final_stream` |
| `/clickup` `/notion` `/docs` `/comments` | `divide_questions → local_search → local_answer` |
| `/attachment` | `divide_questions → read_attachments → answer_from_attachments` |

| Route | Where | Decides |
|---|---|---|
| `route_source` | at START, and again after `divide_questions` | plain question, local command, or attachments |
| `route_evaluation` | after `collect_missing` | answer now, or search the web first |

`build_graph` is at `orchestration/graph.py:47`, with `route_source` at `:32`
and `route_evaluation` at `:25`. State is `VaultState`
(`orchestration/state.py:14`). Evidence accumulates across nodes through a list
reducer.

**The command path** (also called the local path) skips the planner, the
evaluator, the web fallback and query expansion:

| Step | Code | What it does |
|---|---|---|
| Parse | `orchestration/local_request.py:95`, `attachments/request.py:177` | Optional task or page reference, then one question or a `["q1","q2"]` list. Refuses stray words, custom task ids, and a link inside a question. |
| Split | `DivideQuestionsNode`, `orchestration/nodes/divide_questions.py:122` | One sanitized Claude call splits a message into the person's own questions, word for word. On any failure it keeps the questions as typed. |
| Retrieve | `LocalSearchNode`, `orchestration/nodes/local_search.py:27` | One retrieval per question, top 8, optionally narrowed to one task or page. |
| Answer | `AnswerPerQueryNode`, `orchestration/nodes/answer_per_query.py:38`; `LocalAnswerNode`, `local_answer.py:56` | One answer per question on one shared source list. `LOCAL_RULES` tell the writer what it may not do. |

**Model selection** happens once at startup, in `load_models` (`api.py:242`):

| Job | Model | Chosen by |
|---|---|---|
| Plan, judge, review web results, split questions | Claude, always | `ClaudeService`, `api.py:319` |
| Plain-question answer | Claude or Ollama | `GENERATION_BACKEND` (default `claude`) |
| Command answers, `/attachment` reader | Claude behind the sanitization gate, or Ollama | `LOCAL_GENERATION_BACKEND` (default `claude`), `_local_model_server`, `api.py:1959` |
| Reviewer final write-up | Claude or Ollama | `REVIEW_GENERATION_BACKEND` |
| Proposal sections | Claude or Ollama | `PROPOSAL_GENERATION_BACKEND` |
| Sanitizer's generative fallback | Ollama `SANITIZER_MODEL`, never Claude | `api.py:298` |
| Embeddings | Ollama `qwen3-embedding:4b`, 2560 dimensions | `embed/qwen_embedder.py:10` |
| Backup when Claude fails | Gemini, only when `GEMINI_API_KEY` is set | `claude/fallback.py:107`, `:224` |

**Key interfaces.** `ModelServer` protocol (`LLM/interface.py:5`: `generate`,
`stream`, `health`) with `OllamaServer`, `ClaudeGeneration`
(`claude/generation.py:20`), `SanitizingServer` and `FakeModelServer`.
`ClaudeClient` protocol (`claude/interface.py:7`). `Embedder` protocol
(`embed/interface.py:4`). Retrieval has **no** protocol: callers depend on the
concrete `HybridRetriever`, which NFR-4 (modularity) does not allow.

**How Claude is called.** `ClaudeProcessManager` (`claude/process_manager.py:43`)
runs `claude -p` with the prompt on standard input, capped by one process-wide
semaphore (`CLAUDE_MAX_CONCURRENCY`, default 3, VM 1). The timeout is 600 s
with one retry, both hard-coded. When a stream falls back to Gemini before its
first token, a `stage: backup_model` event tells the user.

**Watch out.**
- A typo in `GENERATION_BACKEND` stops startup, but a typo in
  `LOCAL_GENERATION_BACKEND` quietly falls back to Ollama.
- `GENERATION_MAX_TOKENS`, temperature and seed reach Ollama only. The Claude
  CLI ignores them.
- Each retriever holds one database connection for the life of the process,
  shared across threads, with no reconnect logic.

### F3. Corpus ingestion and database

**What it does.** Builds and stores the searchable corpus: HubSpot knowledge
base articles and developer docs (collection `hubspot_docs`, about 2,100
documents and 16,000 chunks), web pages behind external answers, and the
ClickUp and Notion material from F4.

**Pipeline.**

| Stage | Code | Notes |
|---|---|---|
| Discover | `hubspot_scraper/discovery.py:152` | 12 topic pages plus the knowledge base sitemap. The developer docs came from a 314-link list in `vault-core/ingestion/`. |
| Fetch and extract | `hubspot_scraper/extraction.py:19`, `ingestion_pipeline/scrape.py:266` | `#post-body` to Markdown. The web-page path adds public-host (SSRF) checks and trafilatura. |
| Clean | `hubspot_scraper/preprocess_markdown.py`, `ingestion_pipeline/preprocess_markdown.py:225` | Two intentionally different passes |
| Chunk | `ingestion_pipeline/chunk.py:47` | Shells out to the Node CLI `@seifkhaled/auto-embed@1.2.5`. Header-aware. Size and overlap are the tool's own defaults and cannot be set from Python. |
| Embed | `ingestion_pipeline/embed.py:117` | One Ollama call per chunk, no batching |
| Load | `ingestion_pipeline/load_embeddings.py:264` (`replace_file_into_db`) | Delete plus insert in one transaction, per document |
| Inventory | `ingestion_pipeline/inventory.py`, `db/inventory.sql:16` | One row per document: hash, etag, last-modified, failure and miss counters, status |
| Lock | `ingestion_pipeline/locks.py:134` | Per-document lock file, so two writers never interleave |

The canonical content hash is `content_hash` in
`ingestion_pipeline/document.py:367`. It folds whitespace class, because the
knowledge base serves U+0020 and U+00A0 interchangeably.

**Schema** (see section 6.2 for readers and writers). `backend/src/db/migrate.py`
applies every schema file on each start, except `chunks.sql`, which only
Postgres initdb applies. `ops/deploy.sh:192` runs a second, numbered-migration
mechanism (`db/migrations/`, tracked in `vault_schema_migrations`), which is
effectively empty.

**Watch out.**
- **The script that built `hubspot_docs` is not in the repository.** The
  corpus moves between machines as a `pg_dump`
  (`docs/vm-mvp-deployment-plan.md`). Rebuilding from scratch means
  reconstructing that step.
- `db/reindex_embeddings.py` adds a leftover `search_document:` prefix and
  zero-pads vectors, both inconsistent with ingestion. Do not run it
  without fixing it first.
- No tests cover `hubspot_scraper/`, `db/load_embeddings.py` or
  `db/reindex_embeddings.py`.

### F4. Internal sources: ClickUp and Notion

**What it does.** Pulls the company's own project history into a separate
table, `internal_document_chunks` (renamed from `clickup_chunks`), so a plain
question never retrieves client work. Consultants reach it only through
commands, which never leave the machine unsanitized:

| Command | Reads | Code |
|---|---|---|
| `/clickup [task] question` | ClickUp task pages, collection `clickup_internal` | `clickup_retriever`, `api.py:367` |
| `/notion [page] question` | Notion pages, collection `notion_internal` | `notion_retriever`, `api.py:376` |
| `/docs question` | both collections together | `docs_retriever`, `api.py:386` |
| `/comments [task or page] question` (alias `/work`) | discussion threads in `task_comments` | `comment_retriever`, `api.py:360` |

**ClickUp poll** (`clickup/sync.py:1648`, started only when
`CLICKUP_SYNC_ENABLED=1`):

- **Source.** `CLICKUP_SOURCE=gateway` reads the Forge mirror on the tailnet,
  which physically cannot write (`clickup/gateway.py:93`). ClickUp issues no
  read-only tokens, so the mirror is the read-only guarantee. The code default
  is `clickup`, but Compose and the VM set `gateway`.
- **Per task** (`process_task`, `sync.py:1289`). The task becomes a description
  page with a context header (native fields rendered by `clickup/native.py`),
  indexed uploads (PDF, Word, TXT and Markdown), and one comment-thread
  document labelled with a rule-based evidence tier from `clickup/quality.py`.
  Uploads it cannot index go to the reference table (F8).
- **Scope.** A blocked space, a blocked list id, a blocked list name, or an
  allowlist. **Operations is blocked in code by default**, because it holds HR
  and billing data. An empty environment value falls back to the safe default,
  and only the literal `none` switches a block off (`clickup/config.py:34`).
  Templates are labelled `boilerplate`, Scitecs Operations `restricted`. Nothing
  enforces those labels yet (FR-28).
- **Safety.** A stale-write guard (`sync.py:305`), a cursor frozen at the first
  unsettled task, and deletion only after three 404s spanning 72 hours with a
  5% ceiling (`clickup/cleanup.py:228`).

**Notion poll** (`notion/sync.py:1089`, when `NOTION_SYNC_ENABLED=1`) mirrors
ClickUp file for file (ADR-005). Page bodies are rendered from the block tree
(`notion/blocks.py:120`). `python -m src.notion --from-export DIR` ingests an
exported folder insert-only.

**Watch out.** Details and evidence are in section 7.1.
- Under the gateway, ClickUp cleanup never removes anything.
- A `--full` backfill scoped by `CLICKUP_ALLOWED_LIST_IDS` prunes every other
  indexed task. It emptied 54 of 58 documents on 2026-09-16. Scope a backfill
  by `--max-tasks` and `--max-ingests` instead
  (`docs/gateway-ingestion-runbook.md`).
- The gateway serves no attachments, no Docs and no Markdown description, and
  every poll lists the whole corpus (6,158 tasks; minutes per poll). Poll
  hourly on the VM.

### F5. Sanitization gate

**What it does.** Before ClickUp, Notion, attachment, reviewer or proposal
material reaches Claude, it replaces client names, people, emails, keys,
credentials and identifiers with placeholders such as `[[CLIENT_1]]`, and puts
the originals back into the answer as it streams. If it cannot clean a prompt
confidently, it does not send it (FR-12).

**Hardened path** (commands and `/attachment`): `SanitizingServer`
(`LLM/sanitizing_server.py:333`) and `sanitize_texts` (`:294`).

1. Normalise: NFKC, strip invisible characters, escape any literal placeholder.
2. Add extra shapes: seven-digit-plus numbers, web addresses without a scheme,
   `@mentions`.
3. Detect: regex patterns (`sanitize/patterns.py:178`), plus the client-name
   list (`sanitize/client_names.py:58`), plus the GLiNER encoder
   (`sanitize/ner_detector.py:202`, `knowledgator/gliner-pii-base-v1.0`,
   threshold 0.15), combined by `CombinedDetector` (`:171`).
4. Register one placeholder per spelling (`sanitize/registry.py:117`) and
   substitute.
5. Check: `find_residue` and `OUTBOUND_CHECKS` (`sanitize/verify.py:37`, `:73`)
   refuse if anything detected survives. A final sweep replaces or refuses any
   identifier shape left over.
6. Send, then restore placeholders as tokens stream.

A detector failure becomes `SanitizationFailure`. Streaming yields a fixed
"not sent" answer. At most `SANITIZER_MAX_CONCURRENT` (default 2) detections
run at once (`GuardedDetector`, `:137`). The weights are cached at build time,
and the VM verifies an offline inference before the API starts
(`ops/vault-api.service:49`).

**Plain service path** (reviewer and proposal builder):
`SanitizationService` (`sanitize/service.py:97`) with `default_detector`
(`:40`). This path has **none** of the hardening above: no client-name list,
no normalisation, no extra shapes, no final sweep, no concurrency cap. In
`auto` mode it can fall back to the generative detector. The VM forces
`encoder`.

**Measured.** Red-team runs: 0 of 242 planted secrets leaked on the tuning set,
1 of 103 black-box cases, 6 of 217 white-box cases (clients named like a tool
or an ordinary word), and 0 of 124 on the final independent set. Those sets
are no longer independent. Nothing has been measured on real traffic.

**Watch out.**
- The client-name list (`SANITIZER_CLIENT_NAMES_FILE`) is empty until someone
  fills it, and nobody owns it (open question 3). It is the only defence
  against a client named like a tool or an ordinary word.
- `sanitize/` on this branch has diverged from `main`'s copy and owes it a
  port (CLAUDE.md).

### F6. Accounts, sessions and saved conversations

**What it does.** Per-person accounts restricted to company email domains, and
server-side chat history scoped to the signed-in person. Both were ruled
acceptable on 2026-09-16 (ADR-002-session-authentication, still marked
PROPOSED).

| Concern | Code | Detail |
|---|---|---|
| Endpoints | `auth/router.py` | `/api/auth/signup`, `login`, `logout`, `logout-all`, `me`, `change-password`, `policy` |
| Passwords | `auth/passwords.py:55` | Argon2id, t=2, m=19,456 KiB, p=1. At least 12 characters with mixed case and a digit |
| Sessions | `auth/service.py:314`, `db/auth.sql:60` | A database row plus an HttpOnly cookie. Only SHA-256 hashes are stored. Idle 12 h, absolute 7 days, 10 per user |
| CSRF | `auth/deps.py:138` | Double submit: `X-CSRF-Token` header against the session's stored hash |
| Rate limits | `auth/rate_limit.py:44` | Postgres counters per email and per IP; lockout after 5 failures |
| First admin | `auth/store.py:129` | The first account becomes admin, under an advisory lock |
| Password reset | `python -m auth.reset_password <email>` | CLI only. **There is no email of any kind** (ruled 2026-09-09) |
| Gate | `auth/deps.py:203` (`enforced_user`) | On ask, upload, review and every proposal route. `AUTH_ENFORCE=0` is a development escape hatch |
| Conversations | `conversations/router.py` | List, search, read, delete. No rename, no edit, by design: a stored answer is the record |
| Planner history | `conversations/service.py:364` | The last six turns, plain questions only (ADR-004-clickup-stays-local) |
| Web serving | `webui/static_site.py:148`, `webui/request_guard.py:91` | Serves `frontend/dist` with a strict CSP and refuses cross-site writes |

**Watch out.** There is no admin API: disabling or promoting a user is done
in SQL (`require_admin`, `auth/deps.py:183`, has no caller). Session cleanup
runs only inside the weekend sweep, so with `REFRESH_ENABLED=0` the session
and rate-limit tables only ever grow. `messages.retrieved_chunk_ids` is never
filled, so a stored answer cannot yet be traced back to its exact chunks.

### F7. Browser front end

**What it does.** The consultant's whole interface: chat, commands, document
review, and the proposal builder.

- **Stack:** React 19, React Router 7, Vite 7, TypeScript 5.8, Tailwind 4 with
  Radix primitives. No state library and no front-end tests.
- **Pages:** `/ask` (`frontend/src/pages/AskPage.tsx`), `/build-proposal`
  (`ProposalPage.tsx`), `/about`, `/design`, `/login`, `/signup`. Nine more
  routes are placeholders reachable only by URL (`pages/index.tsx`).
- **Chat streaming:** `askQuestion` (`frontend/src/lib/api.ts:84`) reads the
  SSE stream with `fetch` and a `ReadableStream`, not `EventSource`.
- **Command composer:** `frontend/src/lib/commands.ts` builds the command text
  (`buildCommandText`, `:225`). The backend parser remains the authority, and
  the two copies must change together.
- **Storage:** conversations live on the server. Proposals and review
  checklists live in the browser's localStorage (`vault:proposals:v1`), so they
  do not move between browsers and are lost if the browser is cleared.
- **Design system:** every visual value comes from
  `frontend/src/styles/tokens.css`. ESLint fails the build on a literal hex
  colour.

**Watch out.** The web fonts are not committed, so the UI falls back to system
fonts until someone adds them (`frontend/README.md`). `frontend/README.md` and
several comments still describe a UI with no backend.

## 4. Tier 2 features

### F8. `/attachment` and the reference table

Every external link a ClickUp task carries (Google files, web pages, Loom,
Figma), and every upload the index does not take, is recorded in
`task_attachments` (`db/attachments.sql:20`, `attachments/store.py:206`).
`/attachment [task] [link] question` opens the selected files live
(`attachments/fetch.py:150`), reads them window by window (5,000 characters,
300 overlap; `attachments/local_reader.py:60`) behind the sanitization gate,
and answers each question on one source list (ADR-003). Private Google files
cannot be opened without a credential nobody has procured. `ATTACHMENTS_ENABLED`
is 1 in development and 0 on the VM.

### F9. Document reviewer

`/review-document` (alias `/review`) uploads files or a ZIP to
`POST /api/review` (`api.py:1422`). A second graph (`review/graph.py:58`)
analyses each document, researches open questions (the internal corpus first,
then Tavily behind `review/research/gate.py:25`), reviews each document and
then all of them together, and streams a synthesis: summary, readiness verdict
and grouped action items. Archives are expanded with bomb and path-traversal
guards (`documents/archive.py`). **It does not meet FR-17 to FR-21:** there is
no fixed task schema with owner and date, no confirm or discard step, and no
CSV or JSON export. Reviews are not saved on the server.

### F10. Proposal builder

`/build-proposal` turns an uploaded brief into a DOCX proposal through a
bounded wizard over a fact ledger (ADR-002-proposal-builder). Every value is a
`Fact` that records whether it came from the document, the user, the Vault, or
a model assumption (`proposal/model.py:54`). Export is refused while any model
assumption is unconfirmed (`proposal/ledger.py:194`). Endpoints are
`/api/proposal/start`, `turn`, `draft`, `plan`, `generate` (SSE), `edit` and
`export` (`api.py:2062` to `:2894`). The server holds no state between turns;
the browser sends the whole proposal every time. Every model call is sanitized
(`_sanitize_state`, `api.py:2476`). **Nobody has run the whole flow live on the
real stack** (`docs/proposal-builder-plan.md`).

### F11. Slack app

A Slack Bolt app in Socket Mode (`slack_app/main.py:115`) handles one slash
command, `/vault` by default. It calls `POST /api/integrations/slack/ask`
(`api.py:3018`) with a service token, whose SHA-256 is checked on every request
(`auth/service_token.py:24`). It answers from the documentation only: the
client-work commands are refused, because ADR-004-clickup-stays-local keeps
ClickUp material off Slack (`api.py:788`). Answers post publicly to the
channel, and anyone in the workspace can ask. It runs as
`ops/vault-slack.service`.

### F12. Weekend freshness sweep

When `REFRESH_ENABLED=1`, a loop (`refresh/schedule.py:66`) runs one pass per
day on Fridays and Saturdays (`REFRESH_DAYS=4,5`, Monday is 0). It sends a
conditional request per document, compares content hashes, and re-embeds only
what changed, atomically per document (`refresh/sweep.py:324`). A 5xx or a
timeout is never a deletion. A document is soft-deleted only after three
confirmed misses spanning 72 hours, and a pass refuses to remove more than 5%
of a collection (`refresh/sweep.py:924`), as FR-22 to FR-25 require. The same
window also runs the ClickUp and Notion cleanups and the session purge.
Operator commands: `python -m src.refresh --status`, `--report`, and
`python -m src.refresh.backfill`.

### F13. Deployment, CI/CD, backups and health

- **CI** (`.github/workflows/cicd.yml`): on every push and pull request, front
  end lint, types and build; backend ruff (error rules only), compile, schema
  migration run twice, pytest against a real pgvector service, Compose and
  systemd validation, and the ops tests.
- **Deploy:** after CI passes on `main`, the runner joins the tailnet and runs
  `ops/ci-deploy-remote.sh` over Tailscale SSH, which starts `ops/deploy.sh
  <sha>`. That script preflights the environment file (it refuses
  `AUTH_ENFORCE` off, insecure cookies, or an online sanitizer), builds a
  release directory, applies migrations, switches the `current` symlink, and
  gates on `/api/health`. A failed activation restores the previous release.
  **Only code rolls back, never the database.** Set `VAULT_DEPLOY_ENABLED=false`
  to pause.
- **Runtime:** `ops/vault-api.service` (uvicorn, one worker, 2.5 GB cap) on the
  host, and `compose.server.yml` for Postgres and Ollama with digest-pinned
  images. Users reach it through `tailscale serve`.
- **Backups:** `ops/backup.sh` runs `pg_dump`, then a verified test restore.
  Backups are kept 14 days, on the VM only. There is no off-machine copy.
- **Health:** `ops/health-monitor.sh` alerts on a change of `/api/health` state,
  mainly to catch an expired Claude login. The backup and health timers exist
  only as text in `docs/vm-mvp-deployment-plan.md`, not as unit files.

## 5. Tier 3 features

| # | Feature | Code | What to know |
|---|---|---|---|
| F14 | Retrieval evaluation | `backend/bench/retrieval_eval.py`, `bench/data/retrieval_gold_v1.jsonl` | 340 questions, split by id hash into 248 development and 92 held-out. Scores recall@10, nDCG@10, MRR and hit@k per document URL. The held-out split has never been run, and must not be tuned on. |
| F14b | Sanitizer recall bench | `backend/bench/detector_recall.py` | Tests `SanitizationService` only, not the hardened wrapper |
| F15 | Observability | `/api/health` (`api.py:714`), `timing.py:105`, `orchestration/state_logging.py:47`, `logging_config.py` | Health reports each loop as running, enabled-but-stopped, or disabled. Logs are plain text with JSON payloads in `VaultTiming`, `VaultState` and `VaultQuery` lines (FR-29), in a rotating file |
| F16 | Superseded prototypes | `prototypes/ingestion-spike/`, `prototypes/manual-checks/` | Was `vault-core/`, `src/main.py`, `src/rag/service.py` and the three `src/test_*.py`. All of it is out of `backend/src/` and under a `prototypes/` README that says what replaced each piece; `embedded_chunks_test.json` (8.5 MB), read only by commented-out code, is gone. Nothing here runs and nothing imports it |

## 6. Cross-cutting reference

### 6.1 What leaves the machine

| Path | Goes to | Sanitized first |
|---|---|---|
| Plain question: plan, judge, query expansion, answer | Claude (Anthropic); Gemini if the backup is configured | **No**, by ruling 2026-09-16 |
| Plain question: web fallback queries | Tavily | No (built from the missing-information list) |
| `/clickup`, `/notion`, `/docs`, `/comments`: question split and answer | Claude | Yes, hardened path |
| `/attachment`: reader and writer | Claude | Yes, hardened path |
| Reviewer: analysis, review, synthesis | Claude | Yes, plain service path |
| Reviewer: web research | Tavily | Refused if the query holds a placeholder or identifier |
| Proposal builder | Claude, plus Tavily when drafting | Yes, plain service path |
| Slack answers | Slack workspace channel | Not applicable: plain questions only |
| ClickUp and Notion ingestion | Reads from the Forge gateway and the Notion API | Inbound only |
| Embeddings, sanitizer detection | Local Ollama and GLiNER | Never leaves |

### 6.2 Data stores

| Table | Schema | Written by | Read by |
|---|---|---|---|
| `document_chunks` | `db/chunks.sql` | bulk loader, web-evidence indexing, refresh sweep | corpus retriever |
| `internal_document_chunks` | `db/internal_document_chunks.sql` | ClickUp and Notion polls (`ingestion_pipeline/load_rows.py:106`) | `/clickup`, `/notion`, `/docs` |
| `task_comments` | `db/comments.sql` | ClickUp and Notion polls | `/comments` |
| `task_attachments` | `db/attachments.sql` | ClickUp poll, `/attachment` refresh | `/attachment` |
| `ingested_documents`, `sync_cursors` | `db/inventory.sql` | every ingester, every loop | refresh sweep, cleanups, reports |
| `users`, `user_sessions`, `auth_events`, rate limits | `db/auth.sql` | `auth/` | `auth/` |
| `conversations`, `messages` | `db/conversations.sql` | `/api/ask` | `conversations/`, planner history |
| `ingestion_manifest` | `db/chunks.sql` | loader | nothing reads it |

Every vector column is `halfvec(2560)` with an HNSW cosine index, beside a
generated English `tsvector` with a GIN index.

### 6.3 Feature switches

| Variable | Code default | VM | Turns on or changes |
|---|---|---|---|
| `AUTH_ENFORCE` | 1 | 1 (required by deploy) | Sign-in required on answering routes |
| `AUTH_ALLOWED_EMAIL_DOMAINS` | empty (refuses all signups) | company domains | Who can sign up |
| `GENERATION_BACKEND` | `claude` | `claude` | Plain-answer writer |
| `LOCAL_GENERATION_BACKEND` | `claude` | `claude` | Command writer and attachment reader |
| `GEMINI_API_KEY` | empty | set or empty | Backup model |
| `TAVILY_API_KEY` | empty | set | Web fallback |
| `CLICKUP_SYNC_ENABLED` | off | on | ClickUp poll |
| `CLICKUP_SOURCE` | `clickup` | `gateway` | Where ClickUp is read from |
| `NOTION_SYNC_ENABLED` | off | set per deployment | Notion poll |
| `REFRESH_ENABLED` | off | set per deployment | Weekend sweep, cleanups, session purge |
| `ATTACHMENTS_ENABLED` | 1 | 0 | `/attachment` |
| `SANITIZER_DETECTOR` | `auto` | `encoder` (required by deploy) | Which detector the plain service path uses |
| `SANITIZER_CLIENT_NAMES_FILE` | unset | set | The client-name list |

`.env.example` (development) and `.env.server.example` (VM) document about 155
variables, with comments, grouped by subsystem.

### 6.4 HTTP surface

| Route | Auth |
|---|---|
| `GET /api/health` | none |
| `POST /api/ask`, `POST /api/upload`, `POST /api/review` | session + CSRF |
| `POST /api/proposal/{start,turn,draft,plan,generate,export,edit}` | session + CSRF |
| `/api/auth/*` | per route |
| `/api/conversations` (list, search, read, delete) | session |
| `POST /api/integrations/slack/ask`, `GET /api/integrations/slack/status` | Slack service token |
| `/` and every non-API path | the built front end, with SPA fallback |

FastAPI's default `/docs` and `/openapi.json` are not turned off
(`api.py:163`). Whether they are reachable without a session was not tested.

## 7. Findings from the scan

### 7.1 Defects re-checked by hand

Each was confirmed against the code at `adce373`. **All seven were fixed in
the production-hardening pass**, with a regression test each; the table is
kept because what was wrong, and why it was wrong, is worth more to a new
owner than an empty section.

| # | Finding | Evidence | Impact |
|---|---|---|---|
| 1 | ClickUp cleanup ignores `CLICKUP_SOURCE` | `clickup/cleanup.py:271-273` always builds `ClickUpClient`; the poll picks the gateway at `clickup/sync.py:1451` | Under the gateway every check is refused and counted as an outage, so a task deleted in ClickUp is never removed from the index. Fails safe, but the index goes stale. The day is still marked done. |
| 2 | `/attachment <task>` skips the blocked-space check | `clickup/references.py:184` calls `list_is_allowed`, not `task_is_in_scope` (`clickup/documents.py:49`) | When the deployment talks to ClickUp directly with a real token, the references of an Operations task could be recorded and opened. Masked under the gateway, where the live refresh fails. |
| 3 | The Slack answer style never reaches Slack | `slack_ask` builds a fresh body without `response_profile` (`api.py:3035-3037`); the profile is read only from the body (`api.py:905`) | The Slack presentation rules in `generation/prompt_builder.py` apply only to browser calls |
| 4 | Client file names are written to the log | Review stage messages include `document.name` (`review/nodes/analyze_documents.py:122`) and are logged at INFO (`api.py:1539-1543`) | Conflicts with FR-30 (no confidential text in logs) |
| 5 | The refresh report always shows 0 soft-deleted documents | `refresh/report.py:85` counts `soft_deleted` inside a query filtered by `status <> 'soft_deleted'` (`:92`) | Operators cannot see deletions in the report |
| 6 | Middleware order is the reverse of its comment | `api.py:165` calls security headers outermost; Starlette inserts each middleware at index 0 | Responses from the cross-site guard and CORS go out without security headers. Low severity |
| 7 | `VaultState.source` omits `"docs"` | `orchestration/state.py:19` | Type hint only; `/docs` routes correctly |

### 7.2 Reported by the scans, not re-checked by hand

These were leads. Each is marked with what checking it found.

- **Fixed.** The `/attachment` ClickUp client was always `ClickUpClient`
  (`api.py:511`), so under the gateway its live refresh and ClickUp Docs
  failed. It goes through `clickup/source.py` now, with the gateway stating
  in words that it serves no Docs instead of raising `AttributeError` that
  the opener reported as transient.
- **Fixed.** Notion's delete ceiling was a plain ratio
  (`notion/cleanup.py:276`), so an index of fewer than 20 pages could never
  remove a page, which FR-25 requires. Both sweeps now share
  `ingestion_pipeline/deletion.py`.
- **Fixed.** Change-password had no rate limit. It verifies a password, so a
  stolen session cookie was an unlimited guessing oracle and every guess
  bought a full Argon2 verify.
- **Fixed for the read.** `conversations/store.recent_turns` now scopes by
  account in the query, because it feeds the planner's prompt directly.
  `append` is deliberately left to `resolve_target`, and both the module
  docstring and the README say so rather than claiming otherwise.
- **Still open, and deliberate.** `_open_web` follows redirects to any
  address pasted into an in-scope task, including internal ones, and a bare
  `/attachment` question opens every reference with no cap. Blocking private
  addresses would also block a legitimate link to something on the tailnet,
  which is a product decision rather than a bug fix. httpx does strip the
  `Authorization` header on a cross-origin redirect, so the ClickUp token
  does not travel.
- **Still open.** The reviewer's research searches the internal corpus with
  the sanitized query, so client-specific internal knowledge cannot match.
- **Still open, and by design.** The corpus retriever's semantic floor
  removes keyword-only hits, so on the corpus the keyword search can only
  re-rank dense hits. Changing it means re-running the calibration in
  `docs/retrieval-baseline-2026-09-14.md`.

### 7.3 Documentation that disagrees with the code

| Document | Says | Code says |
|---|---|---|
| ~~CLAUDE.md, repository state~~ | ~~`ingestion/`, `data/`, `rag_ingestion_demo/` exist~~ | Settled: the entries are gone |
| CLAUDE.md, ADR-004, ADR-005 | `clickup_chunks` | Renamed to `internal_document_chunks` |
| CLAUDE.md | Chunks of 1,200 characters with 150 overlap | auto-embed's defaults, not set in this repository |
| ~~CLAUDE.md~~ | ~~CI is `linter.yml`~~ | Settled: it says `cicd.yml`, and describes what that job actually runs |
| `backend/src/clickup/README.md` | Finished means status type `closed`; 0 requests per minute | Status name `done`; 80 requests per minute |
| ADR-004-sanitization-detector | Threshold 0.35 | 0.15 |
| ADR-004-clickup-stays-local, `attachments/config.py:48` | The command writer is always Ollama | Claude behind the sanitization gate by default |
| ADR-002-proposal-builder | 13 sections; timeline and pricing not draftable | 12 sections; both draftable |
| `docs/slack-vm-deployment.md` | Status checks `/api/health`; refuses three commands | Checks `/api/integrations/slack/status`; refuses five |
| `frontend/README.md` | No pages, no API client, no auth | All three exist |
| `docs/automated-deployment-overview.md` | Links `continuous-deployment-intern-guide.md` | That file does not exist |
| ~~`backend/README.md`~~ | ~~(empty)~~ | Settled: layout, the two dependency manifests, how to run the checks, and what not to put back in `src/` |
| `docs/adr/` | ADR numbers are unique | ADR-002 and ADR-004 are each used twice |

## 8. Documentation plan

One file per feature, in `docs/handover/features/`, in this order. The first
five let a new owner run, deploy and trust the system. The rest explain it.

| Order | Feature file | Must cover in particular |
|---|---|---|
| 1 | `deployment-and-operations.md` (F13) | Deploy, roll back, pause; backup and restore, including the missing off-machine copy; the timers that exist only in docs |
| 2 | `sanitization-gate.md` (F5) | Both paths and their different protections; section 6.1 of this file; the client-name list |
| 3 | `question-answering.md` (F1) | The plain-question flow end to end; the missing citation check |
| 4 | `internal-sources.md` (F4) | Running the ClickUp and Notion ingests safely; the allowlist backfill hazard; findings 7.1 #1 and #2 |
| 5 | `accounts-and-conversations.md` (F6) | First admin, password reset, disabling a user in SQL, the domain allowlist |
| 6 | `ai-orchestration.md` (F2) | The graph, the command path, model selection, the Gemini backup |
| 7 | `corpus-ingestion.md` (F3) | Rebuilding the corpus, including the build step missing from the repository |
| 8 | `slack-app.md` (F11) | Service tokens; what Slack refuses; finding 7.1 #3 |
| 9 | `weekend-refresh.md` (F12) | The deletion policy; finding 7.1 #5 |
| 10 | `web-frontend.md` (F7) | Pages, streaming client, command composer, design tokens |
| 11 | `attachment-command.md` (F8) | The reference table and what can and cannot be opened |
| 12 | `document-reviewer.md` (F9) | The gap against FR-17 to FR-21; finding 7.1 #4 |
| 13 | `proposal-builder.md` (F10) | The fact ledger and the export gate |
| 14 | `retrieval-evaluation.md` (F14) | How to run it; never tune on the held-out split |
| 15 | `observability.md` (F15) | `/api/health` fields, log lines, what is and is not redacted |

Existing material to link rather than rewrite: `docs/presentation/` (the
manager-level walkthrough), `docs/gateway-ingestion-runbook.md`,
`docs/continuous-deployment.md`, `docs/retrieval-baseline-2026-09-14.md`,
`backend/src/clickup/README.md`, `backend/src/notion/README.md` and the ADRs.

## 9. Confidence

- **Verified:** the composition root and startup wiring (`api.py:242-491`); the
  answer graph (`orchestration/graph.py`); every finding in section 7.1; the
  line numbers of the key symbols cited in sections 3 and 4; the absence of
  server-side citation validation; which documented paths no longer exist.
- **Assumed:** the remaining line numbers, environment defaults and test names
  come from the six scans, which report checking them against the files. The
  VM's actual environment file was not read, so the VM column in section 6.3
  reflects `.env.server.example` and `ops/deploy.sh`, not the live machine.
- **Unknown:** answer quality, routing accuracy and latency on the VM (never
  measured); whether FastAPI's `/docs` page is reachable without a session;
  who owns the client-name list and the email domain allowlist; how the
  `hubspot_docs` corpus was originally built.
