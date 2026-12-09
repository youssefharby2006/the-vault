# Document reviewer

Tier 2. Partial against FR-17 to FR-21.

Upload one or more documents, or a ZIP, and get a grounded review: what each
document says, what it leaves open, how the documents agree or conflict, and a
synthesis with a readiness verdict and grouped action items.

Code: `backend/src/review/`, `backend/src/documents/`, `POST /api/review` in
`api.py`, `frontend/src/components/chat/ReviewProgress.tsx` and
`ReviewResult.tsx`.

## How a user reaches it

Type `/review-document` (or `/review`) in the composer. It switches the
composer into a file drop rather than sending a question.

## Endpoint

`POST /api/review`, multipart, field `files`, session required. Files are
expanded, parsed and identified before the stream opens, so a request that
cannot be processed answers with a status code instead of an error buried in an
SSE body the client has already started reading. A single unreadable file is
not that case: it is reported in the result and the rest of the review runs.

Limits, all in `config.py` and all ceilings rather than expectations:

| Setting | Default |
|---|---|
| `REVIEW_MAX_FILES` | 50 |
| `REVIEW_MAX_FILE_BYTES` | 25 MB |
| `REVIEW_MAX_TOTAL_BYTES` | 100 MB |
| `REVIEW_MAX_ARCHIVE_ENTRIES` | 200 |
| `REVIEW_MAX_ARCHIVE_RATIO` | 100 |

Archives are expanded by `documents/archive.py` with zip-bomb and
path-traversal guards. The ratio guard exists because a zip bomb is small on
disk and enormous once expanded, so a total-size limit alone does not catch it.

## The review graph

A second LangGraph state machine, `review/graph.py`, with its own state
(`ReviewState`) sharing everything underneath: the same Claude client, document
parser, generation service and streaming transport as the answer path.

| Node | What it does |
|---|---|
| `analyze_documents` | One sanitized Claude call per document: what it is, what it contains, what it leaves open |
| `research_needs` | Settles what a document could not, internal corpus first, then Tavily behind `review/research/gate.py` |
| `review_documents` | Findings per document, grounded in that evidence |
| `cross_document_review` | Compares the documents against each other |
| `cross_research` | One bounded pass over questions the comparison raised |
| `final_review` | Organises every grounded finding, restores names, streams the synthesis |

Parsing is deliberately not a node: it happens in the intake layer before the
graph starts.

**The loop is bounded.** `route` returns `finish` once
`state["research_passes"] >= 1`, so a comparison that keeps finding new
questions cannot spin.

`REVIEW_GENERATION_BACKEND` selects who writes the synthesis, independently of
the answer path, because that last stage only arranges findings that already
exist over text that is already sanitized. On a CPU-bound Ollama it measured
183 seconds against 19 through Claude.

## Sanitization

Every Claude call in the reviewer goes through `SanitizationService`, the
plain service path, which is weaker than the hardened one used by the commands.
Names are restored at the API boundary, once. The research step refuses to
send a query to Tavily if it still holds a placeholder or an identifier.

Review stage messages are logged only when the stage is in
`LOGGABLE_REVIEW_STAGES`, an allowlist, because one of them names the uploaded
file and a client file name is client data (FR-30).

## Gap against the requirements

FR-17 to FR-21 describe report upload with structured task extraction. The
reviewer is not that:

- there is no fixed task schema with a title, description, suggested priority,
  source section, owner and date;
- there is no confirm-or-discard step before anything is shown as final;
- there is no CSV or JSON export;
- reviews are not saved on the server, so a review is lost when the page is.

`POST /api/upload` validates a file type and size and parses it, but task
extraction against a schema is not implemented. Anyone picking up FR-17 to
FR-21 should treat the reviewer as adjacent work rather than as the feature.
