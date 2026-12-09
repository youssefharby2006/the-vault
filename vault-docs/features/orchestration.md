# Orchestration and model backends

Tier 1. Built. The fixed state machine that decides what runs, and the
adapters that decide which model does each job.

Code: `backend/src/orchestration/`, `backend/src/claude/`,
`backend/src/gemini/`, `backend/src/LLM/`, `backend/src/generation/`.

## The graph

`build_graph` in `orchestration/graph.py` compiles twelve nodes and two routes
at startup. State is `VaultState` in `orchestration/state.py`.

Paths:

| Question | Path |
|---|---|
| Plain | `plan -> internal_search -> evaluate_internal -> collect_missing -> final_stream` |
| Plain, evidence missing | as above, but `collect_missing -> external_search -> external_review -> final_stream` |
| `/clickup` `/notion` `/docs` `/comments` | `divide_questions -> local_search -> local_answer` |
| `/attachment` | `divide_questions -> read_attachments -> answer_from_attachments` |

Routes:

| Route | Where | Reads | Decides |
|---|---|---|---|
| `route_source` | at START, and again after `divide_questions` | `state["source"]` | Plain question, table command, or attachments |
| `route_evaluation` | after `collect_missing` | `state["missing_information"]` | Answer now, or search the web first |

`state["source"]` is set once, in the API, from the command the person typed.
No node changes it and no model produces it. That is what keeps the product
flows fixed and auditable (FR-16).

`evidence` is the one reduced key in state: `Annotated[list[Evidence],
operator.add]`, so a node returning a list appends to it.

## The command path

Also called the local path. It skips the planner, the evaluator, the web
fallback and query expansion.

| Step | Code | What it does |
|---|---|---|
| Parse | `orchestration/local_request.py`, `attachments/request.py` | An optional task or page reference, then one question or a bracketed list. Refuses stray words, custom task ids, and a link inside a question |
| Split | `orchestration/nodes/divide_questions.py` | One sanitized Claude call splits a message into the questions the person asked, word for word, before anything is retrieved or opened. Any failure keeps the questions as typed |
| Retrieve | `orchestration/nodes/local_search.py` | One retrieval per question, top 8, optionally narrowed to one task or page |
| Answer | `orchestration/nodes/local_answer.py`, `answer_per_query.py` | One answer per question over one shared source list |

`LOCAL_RULES` in `local_answer.py` is appended to the shared answer prompt for
these commands only. It tells the writer to answer each question on its own
evidence, to say plainly when something is not in that source, to refuse a
request to change anything (The Vault only reads), to refuse unrelated
requests, and to present a low-tier evidence claim as unverified.

The split runs only while `LOCAL_GENERATION_BACKEND=claude`, because the
question is going there anyway. With the writer on Ollama nothing leaves the
machine and the node does nothing.

## Model selection

Resolved once, in `load_models` in `api.py`:

| Job | Model | Chosen by |
|---|---|---|
| Plan, evaluate, review web results, split questions | Claude, always | `ClaudeService` |
| Plain answer | Claude or Ollama | `GENERATION_BACKEND`, default `claude` |
| Command answers, attachment reading | Claude behind the sanitization gate, or Ollama | `LOCAL_GENERATION_BACKEND`, default `claude` |
| Reviewer synthesis | Claude or Ollama | `REVIEW_GENERATION_BACKEND`, defaults to `GENERATION_BACKEND` |
| Proposal sections | Claude or Ollama | `PROPOSAL_GENERATION_BACKEND`, defaults to `GENERATION_BACKEND` |
| Sanitizer generative detector | Ollama `SANITIZER_MODEL`, never Claude | `api.py` builds it explicitly |
| Embeddings | Ollama `qwen3-embedding:4b`, 2560 dimensions | `embed/qwen_embedder.py` |
| Backup when a Claude call fails | Gemini | `GEMINI_API_KEY` |

The sanitizer and the embedder deliberately do not follow
`GENERATION_BACKEND`: both read raw material, and sending it to a hosted model
to have it sanitized would be circular.

## How Claude is called

`ClaudeProcessManager` (`claude/process_manager.py`) runs the Claude Code CLI
as a subprocess with the prompt on standard input. No `--model` flag is
passed, so the model is whatever the CLI login defaults to.

- One process-wide `threading.BoundedSemaphore` caps concurrency at
  `CLAUDE_MAX_CONCURRENCY` (default 3, the VM uses 1). It is a threading
  semaphore because planning runs on the event loop while generation can run
  on a LangGraph worker thread.
- Every call logs `queue_wait_ms` and `execution_ms` separately, plus the
  purpose it was queued for. On a machine that serialises generation, that
  distinction is the difference between a slow model and a queued one.
- The timeout is `CLAUDE_TIMEOUT_SECONDS` (600) with one retry, both in
  `config.py`.
- Query expansion gets its own process manager, so a search does not queue
  behind a document review.

Replies that must be structured go through `claude/parser.py`, which unwraps a
fenced or prose-embedded JSON object before parsing, and validates the result:
an evaluation is checked against the chunk list it was given.

## The Gemini backup

`claude/fallback.py` wraps the Claude client. When a Claude call fails, the
same prompt goes to Gemini, with its own pacer honouring
`GEMINI_REQUESTS_PER_MINUTE` and `GEMINI_MAX_CONCURRENCY`. Claude is still
tried first on every call. With no `GEMINI_API_KEY` there is no backup and a
Claude failure surfaces unchanged. When a stream falls back before its first
token, the browser gets `stage: backup_model`.

## Interfaces

| Protocol | File | Implementations |
|---|---|---|
| `ModelServer` (`generate`, `stream`, `health`) | `LLM/interface.py` | `OllamaServer`, `ClaudeGeneration`, `SanitizingServer`, `FakeServer` |
| `ClaudeClient` (`run`, `stream`) | `claude/interface.py` | `ClaudeCLIClient`, wrapped by the Gemini backup |
| `Embedder` | `embed/interface.py` | `QwenOllamaEmbedder` |

## Watch out

- A typo in `GENERATION_BACKEND` stops startup with a clear message. A typo in
  `LOCAL_GENERATION_BACKEND` quietly falls back to Ollama.
- `GENERATION_MAX_TOKENS`, temperature and seed reach Ollama only. The Claude
  CLI ignores them.
- Each retriever holds one Postgres connection for the life of the process,
  shared across threads, with no reconnect logic. It must stay
  `autocommit=True`; see [known-limitations.md](../known-limitations.md).
- `FakeServer` exists so retrieval and generation can be tested without
  Ollama, and is currently underused.
