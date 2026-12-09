# ADR-003  Attachment references and `/attachment`

    Status:  PROPOSED
    Date:    2026-09-04
    Note:    ADR-002 is taken twice, by session authentication on this branch
             and by the proposal builder on main. This is ADR-003 on both
             counts; whichever ADR-002 merges second becomes ADR-004.

## Question

A ClickUp task links to more than its description and its uploaded reports.
Across 29 real submission threads there were 33 linked resources plus 2 Google
Sheets: xlsx, pdf and pptx files hosted by ClickUp, Loom recordings, Figma
boards, and Sheets in the task brief. None of it is indexed, and a consultant
asking "what does the sheet on task X say" had no way to be answered.

Register rows 1 (collection) and 2 (parsing), plus a new product surface.
Ruled by the product owner on 2026-09-04: references are stored, nothing is
indexed; opening happens only on request; the sanitizer redacts and Claude
reads; the local model is accepted as slow; no timeouts; every place a link
appears counts; task only opens all, link only opens one, both opens that one,
neither opens everything.

## Requirements it must not break

- **NFR-1, on-premise internal path.** Only redacted text reaches Claude. The
  detector that redacts is Ollama and never the shared generation backend.
- **FR-12, fail-closed sanitization.** A file that cannot be shown to be clean
  is not sent, and the answer says so.
- **FR-16, no autonomous agents.** The route is fixed: resolve, open, redact,
  read, answer. Which references open is decided by the command's rules before
  the graph runs, never by a model.
- **FR-4, FR-15, FR-20, no fabrication.** Evidence is only what Claude
  extracted from the redacted file; citations carry the reference's real URL,
  attached by the backend.
- **FR-25, a failure is not a deletion.** A task ClickUp cannot show keeps its
  rows; a thread that could not be read keeps its comment-found links.
- **FR-30, no confidential values in logs.** Reference ids and counts are
  logged; titles and the placeholder registry are not.

## Decision

1. **A reference table, keyed on the task, for external documents only.**
   `task_attachments` holds one row per external link, from ClickUp's
   attachment list (a Drive file added through the picker), the description
   and the comments, with `found_in` and the comment id. Uploads are not
   references: the poll ingests them and a question finds them in the corpus,
   so opening one again on request would be work for nothing (ruled
   2026-09-06). Nothing from a file is stored. A reference the task no longer
   carries gets `removed_at`; rows are never deleted.
2. **The poll keeps it current at no extra cost.** The diff rides on every
   task visit the poll already makes (window and comment sweep, one comment
   read serving both), and a second sweep re-reads every other task the table
   knows, because removing an attachment does not move `date_updated`.
3. **`/attachment` resolves before the graph.** Task and attachment
   references are parsed out of the command; a named task is re-read live; a
   link the table does not know is refused, never fetched; the rules above
   decide what opens.
4. **Read on this machine.** SUPERSEDED on 2026-09-06 by ADR-004: the
   opened file is read by the local model, window by window, and answered by
   the local writer; nothing leaves the machine and nothing is sanitized.
   (Until then: redacted by main's sanitizer, read by Claude, restored on the
   way out.)
5. **Several questions, one answer each.** A bracketed list of quoted
   strings. Each attachment is opened and redacted once; Claude is asked
   every question against the same redacted copy; the writer produces one
   answer per question, its evidence numbered from where the previous
   answer's ended, so one source list serves them all.
6. **No timeouts, no caps.** Connect timeouts only on fetches; the Ollama
   request timeout is set to a day in the deployment files.

## Rejected

- **Reading with the local model and skipping the sanitizer.** Nothing would
  leave the machine, but the reading quality of an 8B model on a long
  spreadsheet is the reason the owner asked for Claude.
- **Ranking references and opening the top few on a bare question.** Ruled
  out: a bare question opens everything. Recorded here because it is the
  first thing to revisit if the route proves too slow to use.
- **Indexing attachment text.** The owner asked for references only. It also
  keeps client files out of the retrieval path for questions nobody scoped to
  them.
- **A retriever table for the source.** `attachments` is an on-request
  source, not a corpus, and the command tests pin that.

## Consequences

- A bare `/attachment` question is one detector pass per 6,000 characters of
  every readable reference in the workspace, at roughly a minute per pass on
  the Intel development machine. The M4 will be faster; nothing measured here
  transfers.
- Private Google files answer with a sign-in page and are reported as such. A
  read-only Google service account is the fix and is procurement.
- pptx, eml, webm and drawio are references only until a parser exists.
- main's sanitizer parser rejects the bare `[]` its own prompt invites, which
  fails a clean window closed. The route wraps the model server it hands the
  sanitizer to reshape a list into the object; the package is untouched and
  the fix belongs on main.
- `/ask` still sends the raw question and raw retrieved chunks to Claude. The
  sanitizer is on the branch and that path does not use it. Separate increment.

## Evidence

- 29 sample threads: link locations and file types, in the connector README.
- Sanitizer bench on this machine: 750 characters, 9 planted names, 24
  entities replaced, none leaked, 63.5 s.
- Unit tests for links, extraction, the command, the fetchers, the reader, the
  nodes and the poll hooks; a database-gated test for the table.
