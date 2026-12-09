# Architecture

How the parts of The Vault fit together, and the rules that hold the design in
place. Companion documents: [development.md](development.md) for where to make
a change, [operations.md](operations.md) for running it.

## The shape of the system

```
Browser (React)            Slack (Socket Mode adapter)
      |                              |
      | session cookie + CSRF        | service token
      v                              v
            FastAPI  (backend/src/api.py)
                       |
                       v
          LangGraph answer graph  (backend/src/orchestration/)
             |            |               |
             v            v               v
        retrieval     Claude CLI      Tavily web search
      (Postgres +    (plan, judge,    (only when internal
       pgvector)      review, write)   evidence is missing)
                       |
                       v
              Ollama (embeddings, sanitizer, optional generation)
```

Everything except the Claude CLI, Gemini and Tavily runs on the deployment
machine. Postgres 17 with pgvector holds every store: the corpus, the internal
documents, discussion threads, the document inventory, accounts and saved
conversations.

## Request lifecycle: a plain question

```
Frontend
-> FastAPI /api/ask            session gate, command parse, conversation row
-> LangGraph                   state machine, fixed routes
-> plan                        Claude contextualizes and writes search queries
-> internal_search             hybrid retrieval over the corpus
-> evaluate_internal           Claude judges which passages are usable
-> collect_missing             gathers what is still unanswered
-> [external_search]           only if something is missing: Tavily
-> [external_review]           Claude turns results into labelled evidence
-> final_stream                sources event, then answer tokens
-> SSE back to the browser
-> background: index the external pages that were used
```

Stage by stage:

| Stage | Code | Responsibility |
|---|---|---|
| HTTP entry | `backend/src/api.py` (`ask`, `_answer`) | Require a session, parse the leading slash command, resolve the conversation, build the initial state |
| Plan | `orchestration/nodes/plan.py` | One Claude call: rewrite the question standalone using history, produce search queries |
| Internal search | `orchestration/nodes/internal_search.py` | One retrieval per planned query, top 5, at most three concurrently |
| Evaluate | `orchestration/nodes/evaluate_internal.py` | One Claude call per query: which chunks are usable, what is missing. Builds the `Evidence` list |
| Collect missing | `orchestration/nodes/collect_missing.py` | De-duplicates the missing-information items. Its result is the routing test |
| External search | `orchestration/nodes/external_search.py` | One Tavily search per missing item. A failed search costs that search, not the question |
| External review | `orchestration/nodes/review_external.py` | One Claude call: which fetched text is relevant, as evidence labelled `external` |
| Final stream | `orchestration/nodes/final_stream.py` | Emits the source list once, then streams tokens from the configured generation backend |
| Post-answer | `api.py` (`_index_external_pages`) | Fetches and indexes the pages behind an external answer, outside the request |

The graph is interrupted after `final_stream` so the stream can say `done` as
soon as the answer is complete. Indexing runs as a detached background task.

## Request lifecycle: a command

`/clickup`, `/notion`, `/docs`, `/comments` and `/attachment` take a separate
path that never leaves the machine unsanitized and never reaches the planner,
the evaluator or the web fallback.

```
/api/ask -> parse_command -> local_request or attachment resolution
-> divide_questions   one sanitized Claude call splits a message into questions
-> local_search       one retrieval per question     (table commands)
   read_attachments   open and read the named files  (/attachment)
-> local_answer / answer_from_attachments   one answer per question
-> SSE
```

Details in [features/internal-sources.md](features/internal-sources.md) and
[features/attachments.md](features/attachments.md).

## Architectural rules

### LangGraph owns orchestration

`orchestration/graph.py` compiles one state machine at startup. It holds every
node, every edge and both routing functions. State is `VaultState`
(`orchestration/state.py`), a `TypedDict` that every node reads from and
returns partial updates into.

Two routes, and both are deterministic:

- `route_source` reads `state["source"]`, which the API set from the command
  the person typed. It is never set by a model and no node changes it.
- `route_evaluation` reads `state["missing_information"]`. Non-empty means the
  web fallback runs.

Nothing outside the graph decides what runs next, and nothing inside the graph
calls another node directly.

### Claude reasons, it does not act

Claude is used for contextualization and planning, question decomposition,
evidence evaluation, external-evidence review, and writing the final answer.
It is invoked as the Claude Code CLI in a subprocess
(`claude/process_manager.py` runs `claude -p` with the prompt on standard
input), with a process-wide semaphore limiting concurrency.

Claude has no database handle, no retrieval handle, no file system access
through the product, and no ability to choose a tool. Replies that must be
structured are parsed as JSON (`claude/parser.py`) and validated against what
exists: an evaluation is checked against the chunk list it was given, a plan is
checked for shape. Evidence text is presented to the model as untrusted data,
and the answer prompt says so explicitly.

### Python services do the work

Retrieval, web search, generation transport, ingestion, persistence, parsing
and citation assembly are ordinary Python. Each sits behind a small interface:

| Interface | File | Implementations |
|---|---|---|
| `ModelServer` | `LLM/interface.py` | `OllamaServer`, `ClaudeGeneration`, `SanitizingServer`, `FakeServer` |
| `ClaudeClient` | `claude/interface.py` | `ClaudeCLIClient`, with a Gemini backup wrapper |
| `Embedder` | `embed/interface.py` | `QwenOllamaEmbedder` |
| `Detector` | `sanitize/interface.py` | `NerDetector`, `SemanticDetector`, `ClientNames`, `CombinedDetector` |
| `SearchClient` | `tools/interface.py` | Tavily, through `tools/external_search.py` |

Retrieval is the exception: there is no `Retriever` protocol, and callers
depend on the concrete `HybridRetriever`. See
[known-limitations.md](known-limitations.md).

### Internal retrieval happens first

Internal and external search are not parallel. `internal_search` always runs;
`external_search` runs only when `evaluate_internal` reported missing
information, which `collect_missing` collects and `route_evaluation` tests.
With no `TAVILY_API_KEY`, or with a failed search, the answer is written from
internal evidence alone and a `stage` event tells the user. With no usable
evidence at all, `final_stream` never calls the model and returns a fixed
sentence: "There is not enough reviewed evidence to answer reliably."

### Research loops are bounded

The answer graph has no loop. The document reviewer graph has exactly one:
`cross_document_review` may trigger `cross_research` once, and `route` in
`review/graph.py` stops on `state["research_passes"] >= 1`. Any new loop needs
the same kind of hard counter in state.

## Evidence and citations

`Evidence` (`LLM/model.py`) is the only thing the writer sees:

```python
@dataclass
class Evidence:
    source: Literal["internal", "external", "document"]
    title: str
    url: str | None
    text: str
    source_pipeline: str | None = None
```

How retrieved text becomes evidence:

1. `HybridRetriever.retrieve` returns `RetrievedChunk` objects carrying the
   chunk id, text, `source` (the document URL), the fused score, the raw
   cosine score, the keyword score and the collection.
2. `evaluate_internal` asks Claude which chunk indices are usable, then builds
   one `Evidence` per accepted chunk, de-duplicated by chunk id, with
   `source="internal"` and the chunk title and URL.
3. `review_external` builds `Evidence` with `source="external"` from the Claude
   review of the fetched pages, carrying each page title and public URL.
4. A document the user attached to the question becomes `source="document"`
   evidence, with the file name as the title and no URL.

How markers are assigned: `final_stream` numbers the evidence list from 1 and
emits one `sources` event listing `{id, title, source, url}` before any token.
`generation/prompt_builder.py` renders each item as a block headed `[n]` with
its source type, title and URL, and instructs the model to cite those exact
markers inline and to write no reference list. The command paths pass
`first_marker` and `markers` so several answers in one response share one
numbered source list, and so several passages from one document share one
number.

How a citation resolves: the `sources` list is the map. The browser
(`frontend/src/components/chat/ChatMessage.tsx`) matches each `[n]` in the
answer text to the source with that marker and renders it as a link with the
document title and origin. Internal and external stay distinguishable because
`Evidence.source` travels into the `sources` payload and into the stored
message, and the interface styles them differently.

**There is no server-side citation validation.** Nothing checks that every
`[n]` the model wrote corresponds to a supplied source. A marker with no match
renders as plain text. This gap is recorded in
[known-limitations.md](known-limitations.md).

## External evidence ingestion

Pages behind an external answer are indexed for future retrieval, after the
answer, in `ingestion_pipeline/service.py`. What is stored is the extracted
text of the page, never a paraphrase of it, so a later citation resolves to
words the page actually contains.

Provenance is preserved in three places:

- the chunks go into `document_chunks` under collection `external_evidence`,
  with `source_path` set to the page URL;
- an `ingested_documents` row records the URL, title, content hash and
  `origin = 'external_evidence'`, which is what routes a later refresh through
  the right extractor;
- `ingestion_pipeline/provenance.py` admits only `FETCHED` documents.
  `GENERATED` and `UNDECLARED` are refused, and undeclared is the default, so
  model output can never enter the corpus.

A URL already anywhere in the index is skipped before anything is fetched.
Ingestion failure is logged and dropped: the answer was already delivered.

## Important Architectural Constraints

Read these before any significant change.

- **LangGraph owns workflow orchestration.** Routing, branching and sequencing
  live in `orchestration/graph.py`. Do not call one node from another, and do
  not branch on model output anywhere else.
- **Claude performs reasoning but does not receive unrestricted system access.**
  It is a subprocess given a prompt and expected to return JSON or prose. It
  gets no database, no file system and no tool selection.
- **Only registered tools execute orchestration actions.** `VaultSearch` and
  `ExternalSearch` are the two, constructed at startup and handed to nodes. A
  node does not open its own connection or HTTP client.
- **Internal Vault retrieval occurs before external search.** External search is
  a fallback keyed on missing information, never a parallel default.
- **Research loops must remain bounded.** The single extra reviewer pass is
  enforced by a counter in state. Any new loop needs one too.
- **Citation IDs must resolve to real evidence.** Markers are positions in the
  evidence list the writer was given, and the `sources` event is emitted from
  that same list. Never renumber, reorder or filter sources after the event.
- **External sources must retain external provenance.** Source URL and source
  type travel with the evidence, into the `sources` payload, into the stored
  message, and into the index if the page is retained.
- **Secrets and confidential retrieved content are not logged.** `timing.py`
  writes counts and hashes, never prompts, questions, answers, file names or
  client names. Review stage messages are logged only from an allowlist.
- **Failure of external evidence ingestion does not invalidate the answer.**
  Indexing is a detached background task started after the answer streams.
- **Client material is sanitized before it reaches a model off the machine.**
  Everything from ClickUp, Notion and attachments goes through the sanitization
  gate. Plain questions deliberately do not: see
  [features/sanitization-gate.md](features/sanitization-gate.md).
- **Nothing a model generated enters the corpus.** The provenance guard sits at
  the ingestion boundary, not inside any one feature.

## Deviations from the PRD worth knowing

The PRD, summarized in [CLAUDE.md](../CLAUDE.md), requires a fully on-premise
internal path. Three accepted deviations are on record:

1. **Generation goes through Claude** (`GENERATION_BACKEND=claude`, ruled
   2026-09-16). Local generation was unusable on the target hardware.
   `GENERATION_BACKEND=ollama` reverses it.
2. **Plain questions are not sanitized** (ruled 2026-09-16). The corpus half is
   public HubSpot documentation, and client work has its own commands, which do
   sanitize. The residual risk is that the split is convention, not enforcement.
3. **Per-person accounts and server-side session rows** instead of the shared
   login and signed token the PRD describes (ruled 2026-09-16, ADR-002).

Production also runs on a Proxmox VM with 12 GB of RAM, not the Mac mini M4 the
PRD assumes.
