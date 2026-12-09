# ADR-005: The Notion connector shares ClickUp's tables and path

Status: PROPOSED, 2026-09-15. Register row 1 (collection and connectors),
open question 1 (which internal source accompanies HubSpot Documentation).

## Context

The Notion workspace is the internal-source candidate for open question 1,
and the team was handed a 463-page export of it. A connector existed on the
`notion-ingestion-pipeline` branch with three tables of its own
(`notion_chunks`, `page_comments`, `page_attachments`) and a 1,500-line sync.
The 2026-09-14 feature map for porting ClickUp's pipeline ruled that every
source uses the same tables, the same inventory and the same commands.

## Decision

- One module, `backend/src/notion/`, with the same files as `clickup/` and
  the same rules where a concern is shared: content-hash three-way decision,
  replace in one transaction, inventory row after commit, cursor frozen below
  the first unsettled page, stale-write guard under the document lock, three
  confirmed misses across 72 hours and a 5% ceiling before removal.
- Notion pages go into `clickup_chunks` under `notion_internal`, discussions
  into `task_comments` under `notion_comments`, links into `task_attachments`
  with a new `origin` column. The retriever gains a collection filter so
  `/clickup` and the new `/notion` never see each other's rows; `/comments`
  reads both. ClickUp's cleanup and reference sweep filter on `origin`.
- Identity is `https://www.notion.so/<32-hex id>`, never the title-carrying
  URL Notion returns, so a rename is a replace.
- `notion` joins `LOCAL_SOURCES`: no planner, no evaluator, no web fallback,
  the same sanitizing gate, turns kept out of the planner's history.
- `export.py` reads the handout's Notion-flavored markdown into the same
  `Page` model, with its own cursor. Export imports only seed missing page
  bodies: snapshots cannot establish live resource absence or safely order
  replacements using extraction timestamps.
- Discovery is uncapped; only expensive rebuilding has a per-poll budget.
- Live polls, export imports and cleanup run under one shared cross-process
  maintenance lock, acquired before source reads. Concurrent maintenance is
  deferred. Existing document locks still protect individual writes.
- Configured scope is limited to direct database children. Nested and
  standalone pages are excluded when either database allow/block list is set;
  both lists empty retains ordinary shared-page ingestion. A live full poll
  withdraws readable, previously indexed pages that no longer meet this rule.

## Consequences

- One contract change: `task_attachments.origin` (default `clickup`), and
  `attachments.store.sync_task`, `task_ids_known` and
  `forget_removed_before` take an `origin`. Consumers named and updated:
  `clickup/cleanup.py`, `clickup/sync.py`.
- Not built, deliberately: indexing linked Google files, referencing
  Notion-hosted uploads the poll does not index (their links expire),
  `/attachment <page link>`, inline block comments, status groups.
- The baseline review aligned `NOTION_SENSITIVITY` with `client-confidential`;
  the export's own `sensitivity` overrides it. See
  [the review](../notion-ingestion-baseline-review.md) for remaining deviations.
