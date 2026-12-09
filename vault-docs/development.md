# Development guide

For an engineer changing the repository. Read
[architecture.md](architecture.md) first: most of this document is about
keeping a change inside the layer it belongs to.

## Where to make changes

| Change | Where it belongs | Do not put it in |
|---|---|---|
| API behaviour, request or response shape | `backend/src/api.py`, or a router under `auth/`, `conversations/` | A graph node |
| Workflow order, branching, a new step | `backend/src/orchestration/graph.py` plus a node in `orchestration/nodes/` | `api.py` |
| What Claude is asked, and how the reply is read | `backend/src/claude/prompts.py`, `claude/parser.py`, `claude/service.py` | A node, which should only call the service |
| Internal retrieval, fusion, filters, SQL | `backend/src/retrieve/hybrid_retriever.py` | A node, or raw SQL anywhere else |
| Which corpus a question reads | `backend/src/orchestration/commands.py` and `tools/vault_search.py` | Anything that inspects the question text downstream |
| External search | `backend/src/tools/external_search.py` | A node calling an HTTP client directly |
| The evidence model | `backend/src/LLM/model.py` (`Evidence`), `retrieve/model.py` (`RetrievedChunk`) | A local dict shaped like evidence |
| Answer wording, rules, citation instructions | `backend/src/generation/prompt_builder.py` | The node, which only streams |
| Which model does a job | `backend/src/config.py` and `load_models` in `api.py` | A hard-coded backend inside a service |
| Citation rendering | `frontend/src/components/chat/ChatMessage.tsx` | The prompt, unless the marker format itself changes |
| Corpus ingestion, chunking, embedding, loading | `backend/src/ingestion_pipeline/` | `api.py` |
| A source connector | `backend/src/clickup/`, `backend/src/notion/`, `backend/src/hubspot_scraper/` | The ingestion pipeline, which is source-agnostic |
| Freshness, re-indexing, deletion policy | `backend/src/refresh/`, and the per-connector `cleanup.py` | A connector poll |
| Anything client material must survive before leaving the machine | `backend/src/sanitize/`, `LLM/sanitizing_server.py` | A caller doing its own redaction |
| Schema | `backend/src/db/*.sql`, applied by `db/migrate.py` | An ad hoc `ALTER TABLE` at runtime |
| Persistence of conversations | `backend/src/conversations/store.py` and `service.py` | `api.py`, which should call the service |
| Accounts, sessions, rate limits | `backend/src/auth/` | Any route doing its own check instead of `auth.deps.enforced_user` |
| Front-end behaviour | `frontend/src/` | The backend, for anything presentational |
| Visual values | `frontend/src/styles/tokens.css` and `frontend/src/design/variants.ts` | A literal colour in a component, which ESLint fails |

Two rules that catch most misplacements:

- **A node does no I/O of its own.** It receives a service in its constructor
  and calls it. If a node needs a new capability, add it to the service.
- **`api.py` does no reasoning.** It parses, gates, resolves and streams. Any
  decision about what to do next belongs to the graph.

## Adding or modifying workflow behaviour

State, nodes and routes:

1. **State** is `VaultState` in `orchestration/state.py`. Add a key with a
   comment saying who writes it and who reads it. Keys are optional
   (`total=False`), so every reader uses `state.get(...)` with a default.
   `evidence` is the one reduced key: it is `Annotated[list[Evidence],
   operator.add]`, so returning a list from a node appends rather than
   replaces.
2. **A node** is a small class with the services it needs in `__init__` and a
   `run(self, state)` that returns a dict of partial updates. Return only the
   keys it owns. Nodes may be `async def` or `def`; LangGraph runs a sync node
   on a worker thread.
3. **Registration** happens in `build_graph`: construct the node, `add_node`
   it under a name, then wire edges. The node name is what appears in the
   stage timing line and in the state log, so name it after what it does.
4. **A route** is a plain function of state returning a string key, wired with
   `add_conditional_edges`. It must read only state that a previous node
   wrote. Never call a model inside a route.

Conventions visible throughout the graph:

- **Streaming is through the LangGraph stream writer.** A node that wants to
  say something to the browser calls `get_stream_writer()` and writes
  `{"event": ..., "data": ...}`. Only `stage`, `sources` and `token` are
  forwarded to the client (`GRAPH_EVENT_TYPES` in `api.py`); anything else is
  dropped. Wrap the call so that running outside a graph does not fail.
- **Degrade, do not raise.** External search, external review and attachment
  reads all catch their own failures and return empty results with a logged
  reason, because an answer from internal evidence is better than an error.
  The planner and the evaluator are the deliberate exceptions: if they fail the
  question fails.
- **A new source is a `source` value, not a new graph.** Add it to `COMMANDS`
  in `orchestration/commands.py`, decide whether it belongs in `LOCAL_SOURCES`
  (never leaves the machine, never reaches the planner) and whether it is a
  table or opened on request, then give `VaultSearch` a retriever for it.
- **Nothing in the graph changes `state["source"]`.** It is set once in the API.

## Adding configuration

Configuration is environment variables read at import time into module-level
constants. There is no settings framework.

| Scope | File |
|---|---|
| Models, generation backends, Claude limits, reviewer limits, Gemini backup, metrics | `backend/src/config.py` |
| Accounts, sessions, cookies, rate limits, CORS | `backend/src/auth/config.py` |
| ClickUp connector | `backend/src/clickup/config.py` |
| Notion connector | `backend/src/notion/config.py` |
| Weekend sweep | `backend/src/refresh/config.py` |
| Attachment command | `backend/src/attachments/config.py` |
| Slack adapter | `backend/src/slack_app/config.py` |
| Retrieval floor | `backend/src/retrieve/hybrid_retriever.py` (`MIN_SEMANTIC_SCORE`) |
| Generation budget | `backend/src/generation/service.py` (`MAX_TOKENS`) |

Rules the existing settings follow:

- **Default to the safe value.** A missing or empty scope block falls back to
  its default rather than to "no restriction": `clickup/config.py::_ids`
  treats an empty string as unset, and only the literal `none` switches a
  block off.
- **Validate at startup, not at first use.** `MetricsSettings.from_env` raises
  on a bad value at import; `auth_config.validate()` runs first in
  `load_models`; `config.require_credentials()` refuses a gateway key pointed
  at the ClickUp API.
- **Document the new variable in both example files**: `.env.example` for
  development and `.env.server.example` for the VM. They are the reference, and
  [configuration.md](configuration.md) groups the ones that matter.
- **A feature switch reads as off when unset**, except where being off is the
  unsafe answer (`AUTH_ENFORCE`, `METRICS_ENABLED` and the ClickUp scope blocks
  default on).

## Testing changes

Run the same checks CI runs. From the repository root, with `backend/.venv`
active and `PYTHONPATH=backend/src`:

```bash
python -m ruff check --select E4,E7,E9,F backend/src backend/tests
python -m compileall -q backend/src backend/tests
python -m pytest backend/tests -q
```

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

Many backend tests need PostgreSQL with pgvector and skip themselves without
it, so a green local run proves less than CI does. See
[backend/README.md](../backend/README.md) for the throwaway container recipe.
`tests/test_clickup_stop.py` waits on real timers and takes over 90 seconds;
run targeted files while working.

Which tests to update:

| Change | Tests |
|---|---|
| Graph routing or a new node | `tests/test_local_route.py`, `tests/test_command_state.py`, `tests/test_graph_streaming.py`, `tests/test_commands.py` |
| Retrieval, fusion, filters, SQL | `tests/test_hybrid_retriever.py`, `tests/test_citation_titles.py`, `tests/test_retrieval_eval.py` |
| Claude prompts or reply parsing | `tests/test_claude_parser.py`, `tests/test_claude_generation.py`, `tests/test_model_fallback.py` |
| Citations and markers | `tests/test_prompt_first_marker.py`, `tests/test_citation_titles.py` |
| External search or the fallback path | `tests/test_external_fallback_degrades.py`, `tests/test_external_ingest_guard.py`, `tests/test_external_ingest_recovery.py`, `tests/test_external_inventory.py` |
| Ingestion | `tests/test_ingestion_chunk.py`, `tests/test_ingestion_scrape.py`, `tests/test_ingestion_guard.py`, `tests/test_pipeline_integration.py`, `tests/test_ingestion_pipeline_script.py` |
| API streaming and SSE | `tests/test_graph_streaming.py`, `tests/test_ask_response_modes.py`, `tests/test_ask_persistence.py`, `tests/test_answer_before_indexing.py` |
| Sanitization | `tests/test_sanitize.py`, `tests/test_sanitize_ner.py`, `tests/test_sanitize_final.py`, `tests/test_sanitizing_server.py`, `tests/test_client_names.py`, `tests/test_sanitize_recall.py` |
| ClickUp or Notion connector | the `tests/test_clickup_*.py` and `tests/test_notion_*.py` families |
| Auth or conversations | `tests/test_auth_*.py`, `tests/test_conversations_*.py` |
| Freshness sweep | `tests/test_refresh_*.py`, `tests/test_deletion_ceiling.py` |
| Metrics and timing | `tests/integration/`, `tests/test_timing.py`, `tests/test_timing_coverage.py` |
| Dependencies | `tests/test_dependency_manifests.py` fails unless a package is added to both `pyproject.toml` and `requirements.txt` |

`LLM/fake_server.py` exists so retrieval and generation can be tested without
Ollama. Use it rather than reaching for a real backend in a test.

## Codebase conventions

Only what is visible throughout the repository.

**Python**

- `backend/src/` is flat on the import path. Modules import siblings by bare
  name (`from documents.parser import DocumentParser`). There is no
  `backend.src.` prefix anywhere, and `pyproject.toml` puts `src` on the path
  for pytest.
- Typed contracts are dataclasses or `TypedDict`, in a `model.py` beside the
  code that owns them. Interfaces are `typing.Protocol` in an `interface.py`.
- `from __future__ import annotations` in newer modules; modern built-in
  generics (`list[str]`, `str | None`) everywhere.
- Comments explain why a line exists, usually with the failure that caused it.
  This is the strongest convention in the codebase: when you change something
  that carries such a comment, update the comment or the reasoning is lost.
- Errors are specific exception types defined next to their raiser
  (`AttachmentRequestError`, `LocalRequestError`, `NotIndexable`,
  `ConversationNotFound`), caught at the boundary and turned into a response.
- Logging is `logging.getLogger(__name__)` for narrative and
  `timing.log_timing` for measurement. Never log prompt text, question text,
  answers, file names or client data.
- Blocking work called from async code goes through `asyncio.to_thread`.
- Long-running background loops take a `threading.Event` and check it between
  units of work so a reload does not abandon a half-written document.
- Every SQL file is idempotent, because CI applies the schema twice.

**TypeScript and React**

- Function components, named exports, `.tsx` per component; hooks in
  `src/hooks/` named `use-*.ts`.
- Domain types live in `src/types/domain.ts`; transport lives in `src/lib/`.
  A component does not call `fetch`.
- Every visual value comes from `src/styles/tokens.css` through
  `src/design/variants.ts`. ESLint fails a literal hex colour in a component.
- The path alias `@` maps to `frontend/src`.
- `frontend/src/lib/commands.ts` is a deliberate mirror of
  `backend/src/orchestration/commands.py`. The backend parser is the authority;
  change both together.

**Both**

- Pinned dependency versions.
- Read-only toward external systems unless a write is the explicit point. The
  ClickUp gateway physically cannot write; the Notion token is read-only.
- Fail safe, never fail silent: refuse with a reason and log it.

## House style for documentation

Repository documents use structured Markdown, no emojis, no em dashes, and
short paragraphs. Substantial answers end with what is known, what was
assumed, and what is still open.
