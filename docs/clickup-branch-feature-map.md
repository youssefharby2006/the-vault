# ClickUp branch feature map: essentials for the Notion pipeline

This condenses the ClickUp review of `origin/accounts-and-conversations` at
`53f41c9` (2026-09-14) into **11 testable capabilities** for a Notion implementation.
These are acceptance criteria, not claims that the Notion pipeline already passes
them. Branch module names below are reuse pointers; they may differ from this checkout.

Use one fictional project throughout testing: an allowed **Client Projects**
database containing a **CRM Migration** page, a PDF report, a linked spreadsheet,
and a discussion. Add an unrelated **HR** database to test exclusion. Command names
such as `/notion` below are illustrative until the query interface is decided.

## 1. Import only eligible content

**Feature:** Read pages within configured databases or page roots. Apply an explicit
eligibility rule per source; a wiki page does not need to inherit ClickUp's
finished-task rule. The connector must not modify Notion content.

**Scenario:** Configure Client Projects to include only pages marked Done. CRM
Migration is Done, another project is Draft, and HR is outside the allowed scope.
Run a sync.

**Pass:** CRM Migration is indexed. The Draft project and HR produce no documents,
comments, or live references. A separately allowed wiki page with no status is
indexed when its configured rule permits it. Recorded API calls contain no source
mutations.

## 2. Turn a page into searchable knowledge with context

**Feature:** Read the complete page body, including pagination and nested blocks,
and turn it into structured text. Give each document a stable identity derived
from its source id. Carry title, parent/database context, source link, and selected
properties into retrievable chunks; retain origin and sensitivity metadata.

**Scenario:** CRM Migration contains a heading, a nested checklist, and a mapping
table on a later block-results page. Its Client property is Acme. Import it, then
rename the page to CRM Migration Playbook and sync again.

**Pass:** Searchable text includes the nested checklist, later table, and selected
Client value. Retrieved chunks identify their page and context. The rename updates
the existing document without creating a second identity; its citation still opens
the page. A failed block-results page cannot publish a partial replacement.

## 3. Index supported files

**Feature:** Treat each supported file as its own document under its parent page.
Reuse the existing PDF, Word, and text readers. Use stable source ids for identity,
refresh download URLs on retry, and enforce byte and parsed-text limits. Send the
Notion token only to the Notion API host.

**Scenario:** Attach `migration-report.pdf` containing “Rollback window: 48 hours.”
The first download URL fails; the retry obtains a fresh URL. A second attachment
exceeds the configured size limit.

**Pass:** The PDF text is searchable and cites CRM Migration. There is one PDF
document despite the URL change. The oversized file is counted with a reason;
any previously indexed version is retained. File-host requests carry no Notion
API token. Empty or unsupported parses are reported rather than indexed.

## 4. Search discussions separately

**Feature:** Store a page's supported discussions separately from its documentation,
with author, date, and thread order. Recheck discussions independently of page-body
changes. Replace a discussion only after its complete read succeeds.

**Scenario:** The report says 48 hours, but a discussion says “For Acme, allow 72
hours.” Ask the documentation route and the comments route about the rollback
window. Then edit the discussion to 96 hours without changing the page body.

**Pass:** Documentation retrieval returns the report; comments retrieval returns
the discussion. After a discussion recheck, the comments source contains 96 hours
and no obsolete 72-hour chunk. A failed comment-results page retains the previous
complete version. An empty comments search does not fall back to documentation.

## 5. Open linked material on request

**Feature:** Track supported links and files that are not indexed, then open a
selected reference when asked. Refresh a specifically requested page before
resolving its references. Report what could not be read.

**Scenario:** Add a supported spreadsheet link to CRM Migration after the last
poll. Request that spreadsheet through the page and ask “Which mappings are
incomplete?” One other selected reference requires sign-in.

**Pass:** The new spreadsheet is discovered and read on demand; it does not become
an indexed prose document. The answer uses the readable reference and lists the
sign-in failure under `Not read`. An unknown reference or a reference belonging to
another page is refused before fetching. Removing and later restoring the link
updates the same reference record.

## 6. Sync new and changed content without duplicates

**Feature:** Insert new documents, replace changed documents, and skip unchanged
content using stable identity and a content hash. Publish replacement chunks in
one database transaction and record inventory only after the write commits.

**Scenario:** Import a page saying “Launch: Monday.” Run the same sync again, then
change the text to “Launch: Friday” and sync a third time.

**Pass:** The outcomes are `INSERTED`, `UNCHANGED`, and `REPLACED`. The second run
makes no embedding calls for that document. The third leaves only Friday chunks
under the original identity. If the replacement transaction fails, Monday remains
intact and inventory does not claim that Friday was published.

## 7. Recover from failures and overlapping runs

**Feature:** Retry transient failures, continue processing other pages, and resume
without skipping failed work. Advance saved progress only past settled work. Lock
each document and prevent an older read from overwriting a newer committed version.

**Scenario:** A batch contains pages A, B, and C. B fails during embedding while C
succeeds. Restart the worker, and start a second sync for B while the first retries.
Also delay an old read until after a newer version has committed.

**Pass:** C completes despite B's failure. Saved progress still allows B to be
retried; restart catches B without duplicating A or C. Concurrent runs leave one
complete version of B, and the delayed old read cannot replace newer content.
Pages sharing a source timestamp are all processed. A hash detects a difference;
it does not prove which of two versions is newer.

## 8. Remove content that is explicitly withdrawn

**Feature:** After a complete read, remove documents and references the page no
longer contains. Withdraw all of a page's searchable content when a verified status
or scope change makes it ineligible. Keep previously indexed pages in rechecks so
leaving the import filter does not hide their withdrawal.

**Scenario:** Remove the PDF from CRM Migration and complete a sync. Then change
the page from Done to Draft under the rule from feature 1.

**Pass:** The first sync removes the PDF's chunks and inventory, leaving the page
body. The second removes the page's documentation and discussion from retrieval and
marks its references unavailable. A partial page read or failed file download
cannot be mistaken for an explicit removal.

## 9. Clean up missing pages conservatively

**Feature:** Distinguish confirmed missing content from access errors and outages.
The ClickUp cleanup pattern requires at least three confirmed misses spanning at
least 72 hours, resets evidence when the item returns, and blocks a cleanup pass
that would remove more than 5% of known items. Define and verify Notion's missing
predicate before enabling this cleanup.

**Scenario:** With 100 known pages, one page meets that verified missing predicate
at hours 0, 24, and 72. Repeat with timeouts, with a successful read between misses,
and with six pages meeting the deletion threshold together.

**Pass:** The one page survives the first two checks and is fully removed at an
eligible cleanup run after the third. Timeouts add no missing evidence; a successful
read resets it. The six-page pass deletes nothing and reports the threshold breach.
An ambiguous access response alone does not authorize permanent deletion; confirmed
access withdrawal must separately make the content unavailable to retrieval.

## 10. Answer from the selected source, with usable citations

**Feature:** Support Notion-wide and single-page retrieval with one citation per
document. Preserve the branch's separation between documentation, discussions, and
the general corpus through source routing and conversation-history filtering.

**Scenario:** CRM Migration says 48 hours and another project says 24 hours. Ask
`/notion <CRM Migration page link> What is the rollback window?` Then ask an
unrelated general-corpus question in the same conversation.

**Pass:** The scoped retrieval supplies only CRM Migration documents. The answer
says 48 hours with a working page citation, deduplicated across chunks. A scoped
question with no supporting evidence reports that limitation. The general path
receives no isolated Notion content through retrieval or planner history; the
Notion route makes no web-fallback calls.

## 11. Run, stop, and diagnose the connector

**Feature:** Provide a one-pass sync, initial backfill, periodic worker, graceful
stop, health state, and a structured sync report. Report inserted, replaced,
unchanged, skipped, failed, and removed counts, reasons, and progress before/after.
Keep logs to ids, counts, and error types.

**Scenario:** Run a backfill with one valid page, one oversized file, and one
rate-limited request. Stop during the retry wait, restart, and inspect health and
the report.

**Pass:** The worker respects the supplied retry delay while remaining stoppable,
then resumes unsettled work on restart. No partial version is published. Health
distinguishes running, disabled, and enabled-but-stopped. Reports explain the
outcomes without exposing page text, client names, credentials, or signed URLs.

## Implementation boundaries to keep explicit

- **Notion contract:** Verify the selected API version, discovery/pagination,
  timestamp behavior, supported blocks and file properties, and access/deletion
  signals against documentation and a test workspace. Do not assume the old map's
  timestamp precision or use a content hash to order versions.
- **Scope:** Specify allowed roots/databases, status rules, indexed properties,
  supported file/link types, and whether inline or resolved discussions are covered.
  An unavailable discussion is not automatically a deleted one.
- **Integration:** Settle command names and storage boundaries, then wire write and
  retrieval registries, source routing, history filters, backend startup/health,
  frontend commands, and page-id inventory lookups together.

## Reuse guide and test approach

| Capability | Starting points on the reviewed ClickUp branch |
|---|---|
| Scope, page/file conversion | `clickup/client.py`, `model.py`, `documents.py`; add Notion block rendering |
| Discussions and live references | `clickup/comments.py`, `references.py`, `attachments/` |
| Sync, replacement, recovery | `clickup/sync.py`, `ingestion_pipeline/{inventory,load_rows,locks,retry}.py` |
| Withdrawal and missing cleanup | `clickup/sync.py`, `clickup/cleanup.py` |
| Retrieval and operation | `retrieve/hybrid_retriever.py`, `orchestration/`, `conversations/service.py`, `api.py` |

Use synthetic fixtures and a controlled clock for the scenarios above. Verify
committed chunks, inventory, references, retrieved source ids, and recorded calls;
answer wording alone cannot prove ingestion worked. Use database integration tests
for replacement, cleanup, and concurrency. Use a dedicated Notion test workspace
for API-specific behavior. These scenarios are a test plan; no implementation or
live validation is implied by this document.
