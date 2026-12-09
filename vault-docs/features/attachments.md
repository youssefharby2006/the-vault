# Attachment command and the reference table

Tier 2. Built. Off on the VM (`ATTACHMENTS_ENABLED=0`), on in development.

Files a ClickUp task links to or carries are not indexed. They are recorded as
references, and `/attachment` opens the ones a question names, reads them on
this machine, and answers from what it read.

Code: `backend/src/attachments/`, `backend/src/documents/`,
`backend/src/orchestration/nodes/read_attachments.py` and
`answer_from_attachments.py`. Decision: ADR-003.

## The reference table

`task_attachments` (`db/attachments.sql`) holds one row per external link a
task carries (Google files, web pages, Loom, Figma, ClickUp Docs) and, since
the 2026-09-08 ruling, every upload the index does not take. Rows are marked
removed rather than deleted when a link goes, and carry an `origin` column so
ClickUp and Notion rows stay apart.

Every upload has exactly one destination:

| Upload | Destination |
|---|---|
| PDF, Word (docx, docm, dotx, dotm), TXT, and Google Docs, Slides and Drive files shared by link | Indexed into `internal_document_chunks` |
| Anything `/attachment` can read but the index does not take, spreadsheets above all | The reference table |
| Anything nothing can read: an image, a video, a legacy `.doc`, an `.odt` | Neither. Counted in the poll report per file |

A reference that would refuse every time it is asked is noise in a table whose
purpose is opening files. A *link* is judged differently from an upload: a Loom
or a Figma is unreadable and still recorded, because the reference is the only
record that it exists.

## The command

```
/attachment                                  every reference the deployment holds
/attachment 868j1zcc7 question               everything on that task
/attachment <link> question                  that one file
/attachment 868j1zcc7 <link> question        that file on that task
/attachment 868j1zcc7 ["q1", "q2"]           one answer per question
```

The resolution rules are exactly those four cases. A named task is re-read live
first, when a client credential is available. A link the table does not know is
refused. There is no read timeout and no cap on how many files open at once, by
ruling.

## How a file is read

1. **Fetch** (`attachments/fetch.py`). Downloads up to `ATTACHMENT_MAX_BYTES`
   (25 MB). A download that passes the ceiling mid-stream is a counted skip,
   not an error.
2. **Extract text** (`documents/reader.py`). One extractor dispatching to
   `documents/text.py` (Markdown, JSON, logs, config, code, HTML, RTF),
   `documents/slides.py` (pptx, one section per slide with its notes),
   `documents/mail.py` (eml), and `documents/parser.py` (PDF, docx, txt, csv,
   xlsx with cell locators). Before this, office formats and text formats went
   through two different paths, so two places decided what readable meant.
3. **Read window by window** (`attachments/local_reader.py`). Windows of
   `ATTACHMENT_WINDOW_CHARS` (5,000) with `ATTACHMENT_WINDOW_OVERLAP` (300),
   up to `ATTACHMENT_MAX_CHARS` (200,000) per file. One model call per window
   per question, behind the sanitization gate.
4. **Answer** (`answer_from_attachments.py`). One answer per question over one
   shared source list. Partial reads are reported per file in the answer.

The route is built at startup by `_build_attachment_route`. Reader and writer
follow `LOCAL_GENERATION_BACKEND`, never the shared model server. With the
route unconfigured the command says it is switched off rather than falling
through to the corpus.

## Details worth knowing

- A linked Google file carries the label the task gave its link
  (`attachments.links.link_label`), so "the shared reference doc" finds it.
- Linked Google files are re-checked every poll, because editing one in Google
  never moves its ClickUp task.
- A bare task id needs three letters and two digits to be recognised, because
  `30000ms` and `20260913a` were being taken for task ids.
- ClickUp autolinks such as `[bugs.md](http://bugs.md)`, a label that is its own
  host with no path, are not recorded as references.
- A task ClickUp no longer has is cleaned up entirely, including a task with
  nothing left but references: the miss counter then lives on the reference
  rows. The rule is the same three 404s across 72 hours.
- A reference marked removed for longer than
  `CLICKUP_FORGET_REMOVED_AFTER_DAYS` (90, or 0 to keep forever) is forgotten.
  That is housekeeping, so it runs even on a pass where every task was alive. A
  live reference is never forgotten for being old.

## Limits

- **Private Google files cannot be opened.** Nobody has procured a credential
  for them.
- **The gateway serves no attachments**, so under `CLICKUP_SOURCE=gateway` the
  live refresh of a named task has nothing to fetch and the reference table is
  the whole truth.
- `_open_web` follows redirects to any address pasted into an in-scope task,
  including internal ones, and a bare `/attachment` question opens every
  reference with no cap. Both are deliberate: blocking private addresses would
  also block a legitimate link to something on the tailnet. httpx strips the
  `Authorization` header on a cross-origin redirect, so the ClickUp token does
  not travel.
