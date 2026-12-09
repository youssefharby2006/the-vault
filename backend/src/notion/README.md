# Notion connector

The Notion mirror of `clickup/`, file for file: `config`, `model`, `client`,
`documents`, `comments`, `references`, `sync`, `cleanup`, `__main__`, plus
`blocks.py` (the API block tree as Markdown) and `export.py` (a folder of
exported pages read through the same sync). Where the two connectors share a
concern the code has the same name and the same shape, so they can be read
side by side; `clickup/README.md` explains the design and every reason
applies here unless this file says otherwise.

## What it does

Every `NOTION_POLL_INTERVAL_SECONDS` (900) one pass runs:

```
cursor (ms in sync_cursors, name `notion`)
  -> pages edited since it (search sorted by last_edited_time, one-minute overlap)
  -> for each page: re-read it, decide eligibility, render the block tree
       page body                 -> one document
       PDF / Word / TXT / MD uploads -> one document each, downloaded on a fresh URL
       comment threads           -> one document, in the comments table
       external links            -> reference rows, for /attachment
     new -> index, changed -> replace, unchanged -> skip; prune what the page dropped
  -> advance the cursor, or freeze it below the first page that failed transiently
  -> re-check indexed pages least-recently-checked first (comments never move
     last_edited_time, so this is how they arrive)
  -> once per weekend day: the cleanup of deleted or un-shared pages
```

**Eligible** means: not archived or trashed; a finished status
(`NOTION_FINISHED_STATUSES`, default `done,complete,completed,published,active`)
when the page has a Status property, always when it has none; and a page in
scope. With both `NOTION_ALLOWED_PARENT_IDS` and `NOTION_BLOCKED_PARENT_IDS`
empty, all shared pages are in scope. Setting either list enables **direct
database children only**: these lists take database IDs, blocked wins over
allowed, and nested pages, standalone pages and unknown parent types are
excluded. An allowed parent page ID does not enable its children.
A page that stops being eligible loses
its documents on the next read. Discussions remain available on unfinished
pages; archival or leaving scope withdraws them. Its references stay until the
cleanup confirms it gone, unless its parent left scope.

When enabling/changing database filters on an existing index, run a live
`python -m src.notion --full` and check its report. Excluded pages that can be
read lose existing bodies, uploaded documents, discussions and references,
even when new discussion/reference ingestion is disabled. Normal rechecks
also apply the rule to known pages outside the edit window. Failed removals
hold the cursor for retry; unreadable pages follow the confirmed-missing
cleanup policy. An export cannot perform this withdrawal.

## Shared tables, own collections

By the ruling that every source uses the same tables and inventory:

| Holds | Table | Collection |
|---|---|---|
| page bodies and uploads | `internal_document_chunks` | `notion_internal` |
| page discussions | `task_comments` | `notion_comments` |
| external links | `task_attachments` | `origin = 'notion'` |
| inventory and cursors | `ingested_documents`, `sync_cursors` | `origin = 'notion'` |

`/notion` reads `internal_document_chunks` narrowed to its collection; `/clickup` is now
narrowed to its own too, so neither sees the other. `/docs` searches both
document collections together and labels citations by `source_pipeline`.
`/comments` reads the
whole comments table, both connectors' discussions. Each connector's cleanup
and reference sweep filter `task_attachments` on `origin`, which is what
stops a Notion page id being asked of ClickUp and counted as a deleted task.

## Identity

`https://www.notion.so/<32-hex page id>` is the identity of a page and its
citation link; it does not carry the title, so a rename replaces rather than
duplicates. An upload is `<page url>?file=<block id>`, the discussion
`<page url>?comments=1`. Everything a page produced shares the page URL as
its prefix, which is what lets `/notion <page link>` narrow to one page with
the same query ClickUp uses. A signed download URL is never stored.

## Commands

```
/notion   [page link or id]                 question | ["q1", "q2"]
/comments [task link or id, or page link]   question | ["q1", "q2"]
```

Any Notion link works (notion.so, notion.site, app.notion.com) and so does
the bare id. `/clickup` refuses a page and `/notion` refuses a task. Both
take the local path: no planner, no evaluator, no web fallback, the same
sanitizing gate in front of the writer.

## Running it

For the host/systemd deployment, follow the
[server setup and environment guide](../../../docs/notion-server-deployment.md).

```
NOTION_SYNC_ENABLED=1
NOTION_TOKEN=<internal integration secret, read-only capabilities>
```

Share the pages or databases with the integration; sharing is the first
allowlist. Then, from `backend/`:

```
python -m src.notion               # one poll
python -m src.notion --full        # every page, ignoring the cursor
python -m src.notion --cleanup     # remove what Notion no longer has
python -m src.notion --from-export C:\path\to\int26-vault-handout
```

Live sync, export import and cleanup share one `notion-maintenance` lock for
the entire run, including source reads. A competing run defers immediately;
scheduled cleanup stays due after contention, shutdown or failure. Run a
deferred CLI command again after the current job finishes. Answering remains
available while maintenance runs. All workers must share the same backend
`src/ingestion_pipeline/locks` directory; the development Compose bind mount
does this for host and container. Use `docker compose exec backend ...` for
manual jobs against a container deployment instead of a separate checkout.

Page discovery is unlimited. `--max-pages` and `NOTION_MAX_PAGES_PER_POLL`
were removed because truncating timestamp ties could stall forever. Remove
that environment setting from existing deployments; it is no longer read.
Use `NOTION_MAX_INGESTS_PER_POLL` (checked between pages) for expensive rebuilds,
and request pacing for API traffic.

`--from-export` reads a folder of exported pages (`.md` with YAML front
matter and Notion-flavored markdown, the shape of the 2026 handout) through
the storage/chunking/embedding path with its own cursor (`notion_export`).
It only seeds missing page bodies. Existing bodies are preserved, even when
the export has a later extraction date; that date is not a live edit version.
Exports do not reconcile comments, uploads or references, and never prune.
Use the live API sync for updates and withdrawals. Blank pages and
database views produce nothing and say so; a page with a Status of Draft or
Needs Revision is not indexed; the front matter's `sensitivity` is carried
into the inventory row and the chunk metadata. Measured 2026-09-15 on the
handout (baseline review): 459 pages read, 129 with prose, 2 unfinished,
127 eligible documents, the rest blank or
database views; a page's chunks embed at roughly 10 s each on the Intel
development machine, which is the whole cost.

## Known limits

The [baseline review](../../../docs/notion-ingestion-baseline-review.md)
records the acceptance gaps and reproducible sample tests. This connector
has not passed the full ClickUp porting baseline.

The [stress review](../../../docs/notion-stress-review.md) records the safety
fixes and simplifications: uncapped discovery, serialized maintenance and
database-only scope when filters are configured. Its former three failing
regressions are now covered by passing tests of these narrower contracts.

- Only page-level comment threads are read; inline block comments are not.
- An upload the poll does not index (a spreadsheet, a deck) is counted in
  the report and not referenced, because its download link expires within
  the hour and `/attachment` has no way to refresh one yet. External links
  are referenced and `/attachment <link>` opens them; `/attachment <page
  link>` is not yet understood.
- Google files linked from a page are references, not indexed documents.
- The re-check sweep renders every page it visits, several requests each;
  bound it with `NOTION_RECHECK_PER_POLL` on a large workspace.
- Deduplication of the handout's 26 same-title page pairs is not done: they
  are different pages with different ids, and the policy is the team's call.
