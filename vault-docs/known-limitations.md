# Known limitations and technical debt

Everything here is established by the code or by a recorded decision. Nothing
here is speculation about what the product should become.

## Gaps against the requirements

| Gap | Detail |
|---|---|
| No server-side citation validation | Nothing checks that each `[n]` the model writes resolves to a supplied source. The browser matches markers to the `sources` list when rendering; a marker with no match renders as plain text. Citation validity (target 0.95) is unmeasured |
| No reranker | FR-8 asks for a toggleable reranker. There is none, by decision of 2026-09-14. The measurement behind it: hit@5 is 1.000 on reworded questions and 0.903 on the gold set, so a reranker would have little to reorder. This is a PRD deviation that still needs noting there |
| Report task extraction is not implemented | FR-17 to FR-21 want a fixed task schema, a review-and-confirm step and CSV or JSON export. `POST /api/upload` validates and parses a file and stops there. The document reviewer is adjacent work, not that feature |
| `messages.retrieved_chunk_ids` is never populated | The column that would make "show me the evidence behind what it said on Tuesday" answerable. The graph emits sources with a title and a URL, not chunk ids |
| Role claims are not enforced | The role reaches the front end and nothing is gated on it, which is what FR-28 asks for. `sensitivity` labels (`restricted`, `boilerplate`) are written and unused |
| Quality is unmeasured in production | Faithfulness, citation validity, correct abstention, fallback routing accuracy and latency on the VM have never been measured. Only retrieval has a harness, and only on its development split |

## Architectural debt

- **Retrieval has no interface.** Generation is abstract behind `ModelServer`;
  retrieval is not, and every caller type-hints the concrete `HybridRetriever`.
  NFR-4 wants both. An older branch carried a `Retriever` protocol in
  `src/retrieve/interface.py` that the current copy dropped.
- **The retriever connection must stay `autocommit=True`.** It is the one
  long-lived connection in the process and only ever SELECTs. Under psycopg
  defaults the first query opened a transaction that never ended, holding a
  snapshot Postgres could not vacuum past on a table the weekend sweep rewrites
  wholesale, and leaving every later retrieval answering "current transaction
  is aborted" after one failed statement. Guarded by
  `tests/test_hybrid_retriever.py::TestTheConnectionDoesNotHoldATransaction`.
- **Retrieval and generation have almost no tests.** `LLM/fake_server.py`
  exists so they can be tested without Ollama and is barely used. The
  connectors, `auth/` and `conversations/` are the well-covered parts.
- **The sanitizer has two paths of different strength.** The commands use the
  hardened wrapper; the reviewer and proposal builder use the plain service,
  which has no client-name list, no normalisation, no extra shapes, no final
  sweep and no concurrency cap.
- **`backend/src/sanitize/` has diverged from `main`.** A change here is owed
  to `main` as well; [CLAUDE.md](../CLAUDE.md) lists what is outstanding.
- **The two command parsers are separate copies.**
  `frontend/src/lib/commands.ts` mirrors
  `backend/src/orchestration/commands.py`. The backend is the authority and the
  two must change together.
- **Fusion weights and the candidate pool are constructor defaults**, not
  measured optima.
- **The corpus build script is not in the repository.** `hubspot_docs` moves
  between machines as a `pg_dump`. Rebuilding from scratch means reconstructing
  that step.
- **`db/reindex_embeddings.py` is inconsistent with ingestion**: it adds a
  leftover `search_document:` prefix and zero-pads vectors. Do not run it
  without fixing it first.
- **`ingestion_manifest` is written and never read.**

## Operational hazards

- **A `--full` ClickUp backfill scoped by `CLICKUP_ALLOWED_LIST_IDS` is
  destructive.** Every indexed task outside the allowlist falls out of scope
  and is pruned. It emptied 54 of 58 indexed documents on 2026-09-16. Scope a
  backfill by cursor, `--max-tasks` and `--max-ingests`.
- **With `REFRESH_ENABLED=0` no cleanup runs at all**, including the session
  and rate-limit purge, so those tables grow without bound.
- **There is no off-machine backup.** `ops/backup.sh` writes a verified dump to
  the VM and retains 14 days. If the VM is lost, the backups go with it.
- **Only code rolls back, never the database.** A schema change must be
  backward compatible with the release before it.
- **The backup and health timer units exist only as text** in
  `docs/vm-mvp-deployment-plan.md`, not as committed unit files.
- **The GLiNER weights are the one model artefact that is fetched rather than
  served locally.** The image caches them at build time with
  `HF_HUB_OFFLINE=1`; a host-run backend downloads them on first use. Pre-cache
  them before claiming anything about offline integrity (NFR-7).
- **FastAPI's `/docs` and `/openapi.json` are not disabled**, and whether they
  are reachable without a session has not been tested.
- **The gateway is slow.** A 500-task page is about 16 seconds. A full ingest
  of 4,662 tasks took about 17 hours on the VM, 92 percent of it embedding.

## Deliberate decisions that look like bugs

- **`/ask` is not sanitized.** Ruled 2026-09-16. Client-specific questions
  belong on the commands, which do sanitize. The residual risk is that this is
  convention rather than enforcement.
- **`_open_web` follows redirects to any address, including internal ones**,
  and a bare `/attachment` question opens every reference with no cap. Blocking
  private addresses would also block a legitimate link to something on the
  tailnet. httpx strips the `Authorization` header on a cross-origin redirect,
  so the ClickUp token does not travel.
- **The semantic floor removes keyword-only hits on the corpus**, so the
  keyword half can only re-rank dense hits there. Changing it means redoing the
  calibration.
- **Conversations cannot be renamed and messages cannot be edited.** A stored
  answer is the record of what the system said.
- **There is no email anywhere in the product**, so no address verification and
  no reset link.
- **The reviewer researches the internal corpus with the sanitized query**, so
  client-specific internal knowledge cannot match it. Recorded as open.

## Documentation that disagrees with the code

Worth knowing before trusting an older document.

| Document | Says | Code says |
|---|---|---|
| CLAUDE.md, ADR-004, ADR-005 | `clickup_chunks` | Renamed to `internal_document_chunks` |
| CLAUDE.md | Chunks of 1,200 characters with 150 overlap | The `auto-embed` defaults, not set in this repository |
| `backend/src/clickup/README.md` | Finished means status type `closed`; 0 requests per minute | Status name `done`; 80 requests per minute |
| ADR-004-sanitization-detector | Threshold 0.35 | 0.15 |
| ADR-004-clickup-stays-local, `attachments/config.py` | The command writer is always Ollama | Claude behind the sanitization gate by default |
| ADR-002-proposal-builder | 13 sections; timeline and pricing not draftable | 12 sections; both draftable |
| `docs/slack-vm-deployment.md` | Status checks `/api/health`; refuses three commands | Checks `/api/integrations/slack/status`; refuses five |
| `docs/automated-deployment-overview.md` | Links `continuous-deployment-intern-guide.md` | That file does not exist |
| `docs/adr/` | ADR numbers are unique | ADR-002 and ADR-004 are each used twice. Cite by slug |

## Open questions with no owner

From [CLAUDE.md](../CLAUDE.md), and both are security-relevant:

1. Who owns and maintains the client-name list for sanitization
   (`SANITIZER_CLIENT_NAMES_FILE`). It is empty, and it is the only defence
   against a client named like a tool or an ordinary word.
2. Who owns `AUTH_ALLOWED_EMAIL_DOMAINS`.
