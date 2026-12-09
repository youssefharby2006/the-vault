# Question answering

Tier 1. Built. The core product: a consultant asks a plain question and gets a
grounded answer with numbered citations, or an honest statement that the
evidence is not there.

Code: `backend/src/api.py`, `backend/src/orchestration/`,
`backend/src/retrieve/`, `backend/src/generation/`.

## What a user does

Type a question on the Ask page, or send `/vault <question>` in Slack. A
question beginning with a recognised slash command takes a different path; see
[internal-sources.md](internal-sources.md).

## Endpoint

`POST /api/ask`, session required, CSRF token required on the browser path.

Request body:

| Field | Type | Meaning |
|---|---|---|
| `question` | string, required | The question as typed, including any leading command |
| `stream` | boolean, default `true` | SSE when true, a single JSON body when false |
| `conversation_id` | string, optional | Continue an existing conversation |
| `title` | string, optional | Title for a new conversation |
| `document` | object, optional | A parsed document the client holds and returns with each question |
| `response_profile` | `"slack"`, optional | Presentation rules only. Set by the Slack route, not by browsers |

Streaming response events, in order:

| Event | Payload |
|---|---|
| `conversation` | `{conversation_id, created}`, first, before any work |
| `title` | `{conversation_id, title}`, once, only for a new conversation |
| `stage` | `{stage, message}`. On this path: `generating`, `external_unavailable`, `external_partial`, `backup_model`. `/attachment` also emits `reading` per file, and the reviewer emits its own node stages |
| `sources` | `{sources: [{id, title, source, url}]}`, exactly once, even when empty |
| `token` | `{text}`, many |
| `done` | `{answer, latency_ms}`, terminal |
| `error` | `{message, code}`, terminal |

Non-streaming returns `answer`, `sources`, `latency_ms` and the conversation
fields in one JSON body. Errors are `{"error": {"code", "message"}}` with 400
for invalid input, 503 when the graph is not ready, and 500 for execution
failure. Once streaming has begun, a failure arrives as an `error` event.

## How a plain question is answered

1. **Gate and parse.** `enforced_user` requires a session before any retrieval
   runs. `parse_command` finds no command, so `source` is `documents`. An
   unrecognised leading slash is treated as part of the question.
2. **Conversation.** The question row is written before the graph runs, so it
   survives a crash or a disconnect. The last six turns load as planner
   history, built from corpus turns only.
3. **Plan.** One Claude call rewrites the question as a standalone question
   using history, and produces search queries. If an uploaded document is
   attached, it also returns what the document asks for and what it supports.
4. **Retrieve.** One search per planned query, top 5, at most three at once.
   See [retrieval.md](retrieval.md).
5. **Evaluate.** One Claude call per query: which of the retrieved chunks are
   usable, and what is still missing. Accepted chunks become `Evidence`
   de-duplicated by chunk id. This is the FR-9 routing signal; the semantic
   floor is not.
6. **Route.** Missing information sends the question to the web fallback.
   Otherwise it goes straight to generation.
7. **Web fallback** (only when something is missing). One Tavily search per
   missing item, four results each, then one Claude call that reviews the
   results into evidence labelled `external`. A failed search or a failed
   review degrades to internal evidence and emits a `stage` event.
8. **Write.** `final_stream` emits the numbered source list once, then streams
   tokens. With no evidence at all it never calls the model and returns
   "There is not enough reviewed evidence to answer reliably."
9. **After the answer.** The turn is stored. Pages behind an external answer
   are fetched and indexed in the background, into `document_chunks` under
   collection `external_evidence`.

## Behaviour worth knowing

- **Abstention is a first-class outcome.** An empty evidence list produces a
  fixed sentence, not a model attempt.
- **History is corpus-only.** A `/clickup`, `/notion`, `/docs`, `/comments` or
  `/attachment` turn is stored with its source and never reaches the planner.
  A turn recorded with no source is treated the same way.
- **A disconnect is not a lost turn.** Whatever streamed is persisted, marked
  `client_disconnected`.
- **The planner and the evaluator do not degrade.** A Claude CLI failure, or a
  reply that is not JSON twice over, fails the question. Everything downstream
  of them degrades instead.
- **Sources are listed per passage on the plain path**, so one document can
  appear under two markers. Command answers list them per document.

## Measured

Retrieval only, on the development split of a model-written gold set,
2026-09-14: recall@10 0.917, nDCG@10 0.806, against targets of 0.85 and 0.70.
See [retrieval-evaluation.md](retrieval-evaluation.md) and
`docs/retrieval-baseline-2026-09-14.md`.

Not measured: the sealed held-out split, answer faithfulness, citation
validity, correct abstention, fallback routing accuracy, and latency on the
production VM.

## Gaps

- No server-side check that each `[n]` resolves to a supplied source.
- No reranker, by decision on 2026-09-14, although FR-8 asks for a toggleable
  one. The measurement behind the decision is in
  [known-limitations.md](../known-limitations.md).
- `messages.retrieved_chunk_ids` exists but is never filled, so a stored answer
  cannot yet be traced to the exact chunks behind it.
