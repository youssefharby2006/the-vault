# Internal sources: ClickUp and Notion

Tier 1. Built, both polls off by default.

The company's own project history, pulled into a table separate from the
documentation corpus so a plain question can never retrieve client work.
Consultants reach it only through commands, and those commands take the local
path through the graph.

Code: `backend/src/clickup/`, `backend/src/notion/`,
`backend/src/orchestration/local_request.py`, the local-path nodes.
Decisions: ADR-004 (ClickUp stays local), ADR-005 (Notion connector).

## The commands

| Command | Reads | Collection |
|---|---|---|
| `/clickup [task] question` | ClickUp task pages and indexed uploads | `clickup_internal` |
| `/notion [page] question` | Notion pages and their uploads | `notion_internal` |
| `/docs [task or page] question` | both document collections in one ranking | both |
| `/comments [task or page] question` | discussion threads, both connectors | `task_comments` |
| `/attachment [task] [link] question` | files a task links to, opened live | none, see [attachments.md](attachments.md) |

`/work` is still accepted as an alias for `/comments`, because a remembered
command that stopped being recognised would fall through to the corpus path and
take a question about client work to the planner.

All of them share one shape: an optional task or page reference, then either
one question or a bracketed list of questions that each get their own answer
over one shared source list.

```
/clickup 868j1zcc7 what did we agree about the migration
/docs ["what is our onboarding checklist", "who signs it off"]
```

A custom task id such as `PROJ-12` is refused with an explanation: everything
is stored under ClickUp's own id. A link or an id inside a question is refused
deterministically, before anything runs, with a sentence saying references go
before the question list.

## Why they take a different path

Everything from ClickUp is client work, and the ruling of 2026-09-06 is that no
model outside this machine reads it unsanitized. Notion is the company's own
workspace and takes the same path. So these sources get:

- no planner, no evaluator, no web fallback, no query expansion;
- retrieval, or the opened file, straight to the writer chosen by
  `LOCAL_GENERATION_BACKEND`, which is Claude behind the
  [sanitization gate](sanitization-gate.md) by default and Ollama when set so;
- no route into the transcript the planner reads: every turn is stored with its
  source, and planner history is built from corpus turns only.

The one Claude call these commands make before anything is retrieved is
`DivideQuestionsNode`, which splits a message into the questions the person
asked, word for word, through the same sanitization gate. It is not the corpus
planner: a stress run showed the planner padding one question into two
near-identical answers and rewriting "mark that task as done" into a status
lookup, so the refusal never happened.

## ClickUp poll

`clickup/sync.py`, started at API startup when `CLICKUP_SYNC_ENABLED=1`. Also
runnable by hand:

```bash
# from backend/, with PYTHONPATH=src
python -m src.clickup --full                 # every finished task
python -m src.clickup --full --max-ingests 100
python -m src.clickup --cleanup              # remove what ClickUp no longer has
```

**Source.** `CLICKUP_SOURCE=gateway` reads the Forge mirror on the tailnet,
which physically cannot write. ClickUp issues no read-only tokens, so the
mirror is the read-only guarantee. The code default is `clickup`, but Compose
and the VM set `gateway`. `clickup/source.py` is the one switch; never
construct `ClickUpClient` directly. A `vault_...` gateway key pointed at the
real ClickUp API is refused at startup rather than 401-ing silently once per
task.

**Per task.** A task becomes:

- a description page with a context header, with native fields rendered by
  `clickup/native.py` (assignees, priority, tags, dates, hours, checklists) and
  typed into metadata;
- indexed uploads, for the types in `CLICKUP_SUPPORTED_EXTENSIONS`, read for
  structure by `clickup/word.py` and `clickup/pdf.py` so a stored page has the
  shape of a corpus page;
- one comment-thread document, labelled with a rule-based evidence tier
  (`clickup/quality.py`, high, medium or low). The writer presents a low-tier
  claim as unverified;
- reference rows for every upload the index does not take and every external
  link, in `task_attachments`.

**Scope.** A blocked space, a blocked list id, a blocked list name, or an
allowlist. `Operations` is blocked in code by default because it holds HR and
billing data. `Scitecs Operations` is deliberately not blocked: its client
lists are in scope, and the two names are one substring apart. Templates carry
`clickup_sensitivity: boilerplate`, because a gameplan chunks and cites exactly
like delivered client work. Scitecs Operations is labelled `restricted`.
Nothing enforces those labels yet.

An empty environment value falls back to the safe default, and only the literal
`none` switches a block off. That rule exists because the block was once
switched off by a variable that arrived set-and-empty from Compose.

**Safety.** A stale-write guard compares the task's `date_updated` again once
the document lock is held. The cursor freezes at the first unsettled task. A
task ClickUp no longer has is removed only after three consecutive 404s
spanning at least 72 hours, with a 401, 5xx or timeout counting as an outage,
and a ceiling that makes one sweep unable to empty the index.

**ClickUp Docs** are recorded as references and opened live by `/attachment`,
never indexed. Each poll lists every Doc through the v3 API; a Doc no task
links to gets a row marked `found_in = 'workspace'`.

## Notion poll

`notion/sync.py`, started when `NOTION_SYNC_ENABLED=1`. It mirrors the ClickUp
connector file for file and rule for rule: hash-decided replace, inventory
after commit, frozen cursor, stale-write guard, three misses across 72 hours
and a 5 percent ceiling.

Page bodies come from the block tree (`notion/blocks.py`). Identity is
`https://www.notion.so/<id>`, never the title-carrying URL, because titles
change.

```bash
python -m src.notion --from-export DIR   # ingest an exported folder of pages
```

Not built, by decision: linked Google files as documents, references for
Notion-hosted uploads (their links expire), `/attachment <page link>`, and
inline comments.

## Storage

Both connectors share tables, distinguished by `collection` and by the
`origin` or `source_pipeline` column:

| Table | Holds |
|---|---|
| `internal_document_chunks` | Task pages and Notion pages. Renamed from `clickup_chunks`; older documents and ADRs still use the old name |
| `task_comments` | Discussion threads from both connectors |
| `task_attachments` | Every external link and every non-indexed upload, with an `origin` column |
| `ingested_documents` | The shared inventory row per document |

The retriever filters by collection, so `/clickup` and `/notion` never see each
other, and ClickUp's cleanup and reference sweep filter on `origin`.

## Hazards

- **A `--full` backfill scoped by `CLICKUP_ALLOWED_LIST_IDS` is destructive.**
  The sweep considers every finished task in the workspace, so an allowlist
  puts every other indexed task out of scope and it is pruned. This emptied 54
  of 58 indexed documents on 2026-09-16. Scope a backfill by cursor,
  `--max-tasks` and `--max-ingests` instead. Nothing is lost at source and a
  re-ingest restores it, but the failure is silent and fast.
- **The gateway is slower than its guide implies.** A 500-task page is about
  16 seconds and 5 to 7 MB. The first full ingest of 4,662 tasks took roughly
  17 hours on the VM, 92 percent of it embedding at 12.4 seconds a chunk on
  CPU. It resumes from a checkpoint file; see `ops/clickup_ingest.sh` and
  `docs/gateway-ingestion-runbook.md`.
- **The mirror serves no attachments and no Docs**, and refreshes nightly at
  02:00. The poller reads the mirror's `last_sync_at` and does nothing more
  when a complete poll already read that snapshot.
- **Custom task ids do not work** anywhere in these commands.

## Further reading

- [backend/src/clickup/README.md](../../backend/src/clickup/README.md)
- [backend/src/notion/README.md](../../backend/src/notion/README.md)
- [docs/gateway-ingestion-runbook.md](../../docs/gateway-ingestion-runbook.md)
- [docs/clickup-gateway-polling.md](../../docs/clickup-gateway-polling.md)
- [docs/adr/ADR-004-clickup-stays-local.md](../../docs/adr/ADR-004-clickup-stays-local.md)
- [docs/adr/ADR-005-notion-connector.md](../../docs/adr/ADR-005-notion-connector.md)
