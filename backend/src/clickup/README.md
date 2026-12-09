# ClickUp connector

Brings closed ClickUp tasks and their attached reports into the Vault's index,
and re-indexes them when they change.

## Setup

1. Apply the schema additions:

   ```bash
   psql "$DATABASE_URL" -f src/db/inventory.sql
   psql "$DATABASE_URL" -f src/db/comments.sql
   ```

   The second one creates `task_comments`, which `/comments` reads. Without it
   the API still starts, and `/comments` returns nothing.

2. Set the environment (see `.env.example` for the full list):

   ```
   CLICKUP_SYNC_ENABLED=1
   CLICKUP_TOKEN=pk_...
   CLICKUP_TEAM_ID=...
   CLICKUP_ALLOWED_LIST_IDS=901113478234,901114082867
   ```

3. Run the first backfill by hand, so you can watch it:

   ```bash
   uv run python -m clickup.sync
   ```

   After that the API starts the poller itself when `CLICKUP_SYNC_ENABLED` is
   set. `/api/health` reports `clickup_sync` as `running`, `enabled-but-stopped`
   or `disabled`.

To ingest only new work rather than the whole history, seed the cursor before
the first run:

```sql
INSERT INTO sync_cursors (name, position)
VALUES ('clickup', extract(epoch from now())::bigint * 1000);
```

## What happens on each poll

```
cursor
  -> GET /team/{id}/task?date_updated_gt=<cursor>&include_closed=true&subtasks=true
     (all of them, unless CLICKUP_MAX_TASKS_PER_POLL is set; says so if it truncates)
  -> keep tasks whose status.type is "closed"
  -> keep tasks in an allowed list, with an attachment or a real description
  -> GET /task/{id} for attachments
  -> a subtask resolves its parent's name, cached for the length of the poll
  -> for each document (the description, and each PDF/DOCX):
         new       -> chunk, embed, insert
         changed   -> chunk, embed, delete the old rows, insert, same transaction
         unchanged -> nothing
  -> drop documents the task no longer carries
  -> the task's comment thread, hashed and stored apart (see below)
  -> advance the cursor, unless a task failed, or a rebuild budget is set
     (CLICKUP_MAX_INGESTS_PER_POLL) and spent, in which case it freezes and
     the rest is re-read next poll
  -> re-read every indexed comment thread, for the edits the window cannot see
```

Documents then go through the existing pipeline unchanged: `store_markdown`
writes the page where `scrape_url` would have, and `chunk_file`, `embed_chunk_file`
and the loader take it from there.

A subtask is an independent document, not part of its parent's. It has its own
hash and its own lifecycle, so closing one never rewrites the other. Its
provenance header names the parent, because roughly half these documents are
subtasks and a question about one feature otherwise returns siblings with
nothing saying they describe the same piece of work.

## Decisions worth knowing before changing anything

**Finished means `status.type == "closed"` by default, and this workspace is
why.** Two lists, two different meanings for the same type:

| List | `done` type covers | `closed` type covers |
|---|---|---|
| SOLVE Industrial, REE Medical | `qa`, `client qa`, `cancelled` | `Closed` |
| FMS Website Build | `done` | `Closed` |

So type `done` means "in review or abandoned" in one space and "finished" in
another. Only `closed` is unambiguous everywhere, which is why it is the default.

To include a list whose terminal state is named `done`, name it rather than
widening the type:

```
CLICKUP_FINISHED_STATUSES=done
```

That opts in FMS Website Build without also admitting SOLVE's `cancelled`.
`CLICKUP_FINISHED_STATUS_TYPES` exists too, but widening it to `done` will ingest
cancelled work.

**A link in a comment is read from the comment's blocks, not only its text.**
A pasted link becomes a `bookmark` block whose URL is nowhere in the flattened
`comment_text`; the parser appends such links, and links applied to a run of
text, to the comment so the reference sweep and retrieval both see them.
Seen live on 2026-09-07 with a card in a comment.

**A task is read with `include_markdown_description=true`.** A link pasted as a
bookmark card exists only in the markdown description, and a description
indexed from the flattened text loses its headings. Checked live on
2026-09-07: the card's URL was in `markdown_description` and nowhere in
`text_content`.

**Identity comes from ClickUp's ids, never from a download URL.** Those URLs are
signed, expire in about five minutes, and are single-use on workspaces with
private attachments enabled. `canonical_url` keeps query strings, so a
URL-derived key would change on every fetch and index the same report repeatedly.

**A citation points at the task, not the file.** An attachment's identity carries
`?attachment=<id>`, which ClickUp ignores while still opening the task, so the
identity is unique and the link a consultant clicks still works.

**Every download attempt re-reads the task for a fresh URL.** Retrying a spent
link fails identically every time and burns the whole retry budget doing it.

**The cursor is a watermark over contiguous success.** A task whose document hit
a transient failure freezes it; later tasks still run, and the tail is re-read
next poll, where anything already indexed costs one hash comparison. A permanent
failure (unreadable file, deleted attachment) does not freeze it, because it
would never clear.

**Content that disappears at the source leaves the index.** The replace path
covers a document whose text changed. A document that stopped existing (an
attachment deleted, a description cut below the threshold) is removed instead:
its task stops being eligible, and without this nothing would ever look at it
again while its chunks stayed retrievable and citable. Not capped by default:
`CLICKUP_MAX_REMOVALS_PER_POLL` restores a ceiling, and with it the PRD's FR-25
alarm, so a mistyped allowlist stops the sync rather than emptying the corpus.
Without it, every document a poll finds stale is removed in that poll. This is
not inferring deletion from a failure: a task that could not be read never
reaches that code.

**A task that leaves its finished status leaves the index too.** The listing
keeps only finished tasks, which would hide a reopened one for ever. So an
unfinished task updated in the window is kept when the index still holds
documents it produced, and the same prune removes them. Found live on
2026-09-07 by putting a complete task on hold: its report stayed retrievable
until this was added. Its comments and references are unaffected, as for
every visited task.

**Changed means replaced.** The old chunks are deleted inside the transaction
that inserts the new ones. A report that got shorter produces fewer chunks with
different ids, and upserting alone would leave the surplus in the index forever,
retrievable and citable, describing a version that no longer exists.

**A separate collection.** `clickup_internal`, not `external_evidence`. Client
project documents have to stay distinguishable from public web pages at
retrieval time, and they carry `sensitivity: client-confidential` for the RBAC
filter FR-28 will need.

## Testing it yourself

Three tiers. Each needs more than the last, and each proves more.

### 1. No infrastructure needed (30 seconds)

```bash
git fetch origin accounts-and-conversations && git checkout accounts-and-conversations
cd backend && uv sync --group dev && uv run pytest -q
```

Expect on the order of `368 passed, 156 skipped`; the exact numbers move with
the rest of the suite. The skips are the integration tests, which sit
out when there is no database, no Ollama and no `auto-embed`. This tier proves
the parsing, eligibility, identity, status rules, retry behaviour and the
new/changed/unchanged/removed decision. Nothing here touches a network.

### 2. With the pipeline running

```bash
docker compose up -d postgres
docker compose exec -T postgres psql -U vault -d vault_db < backend/src/db/inventory.sql
docker compose exec -T postgres psql -U vault -d vault_db < backend/src/db/comments.sql
ollama serve                      # only qwen3-embedding:4b is needed here
ollama pull qwen3-embedding:4b    # ~2.5 GB. qwen3:8b is for answering, not ingesting
npm install -g @seifkhaled/auto-embed@1.2.5
cd backend && uv run pytest -q
```

Expect the skips to drop to a handful. The ones that now run are the real ones: they run documents through
`auto-embed`, embed them with Ollama and write them to PostgreSQL, then assert
that a shorter revision leaves no orphaned chunks behind and that the text of the
superseded version is gone from the index.

`inventory.sql` and `comments.sql` only run automatically when the postgres
volume is created, which is why those lines are there. Both are idempotent, so
running them on an existing database is safe.

### What the connector actually needs

Worth stating, because it is a much shorter list than the whole product's:

| Reaches | For |
|---|---|
| `api.clickup.com` | the tasks and their attachments |
| Ollama, embedding model only | one vector per chunk |
| `auto-embed` | chunking |
| PostgreSQL | the index and the inventory |

It never touches Claude, Tavily or the generation model. `ANTHROPIC_API_KEY` and
`TAVILY_API_KEY` are not needed to run or test the ingestion path, and neither is
`qwen3:8b`. Anyone testing just this can skip the 8 GB download.

### 3. Against real ClickUp

Needs your own API token: ClickUp avatar (top right) → Settings → Apps → API
Token → Generate. Put it in `.env` at the repository root, which is gitignored.
Do not put it in `.env.example`, which is not.

The team id is the workspace, so it is the same for everyone testing against the
same one, and it is not a secret: it sits in every ClickUp URL. Only the token is
per-person. `curl -s -H "Authorization: $CLICKUP_TOKEN" https://api.clickup.com/api/v2/team`
lists the workspaces a given token can actually reach.

One token per person. They are per-user, they act as their owner in the audit
log, and they only reach Spaces that owner belongs to, so two people running the
same code against the same workspace will see different task lists.

For a deployment, use a dedicated service account rather than anyone's personal
token. ClickUp personal tokens carry the full read *and write* access of their
owner and cannot be scoped down; only OAuth apps have scopes. The connector never
issues anything but GETs, but the credential itself is broader than the code, and
the way to narrow it is Space membership: add the service account only to the
Spaces the Vault should index. It also survives people leaving, and revoking it
does not cut off a human's own access.

```bash
CLICKUP_TOKEN=pk_...
CLICKUP_TEAM_ID=36010450   # Meticulosity, the main shared workspace
CLICKUP_ALLOWED_LIST_IDS=  # set this, see below
```

| Workspace | ID | Holds |
|---|---|---|
| Meticulosity (main, shared) | `36010450` | All client delivery work. Point a deployment here |
| Meticulosity Internship 26' | `90152645002` | The internship boards |
| HireHangar Outbound System | `90152531594` | Spec tickets, no submissions yet |

Everyone works in the main workspace, so one service account added to it reaches
all the delivery work. A token that is not a member of a workspace gets a **401
on tasks while `GET /api/v2/user` still returns 200**, which reads like a bad
credential and is not one.

Then a read-only look at what the connector would do, without writing anything:

```bash
cd backend && uv run python -c "
from dotenv import load_dotenv; load_dotenv('../.env')
from clickup.client import ClickUpClient
from clickup.documents import task_is_eligible
with ClickUpClient() as c:
    for t in c.finished_tasks_since(0, limit=20):
        full = c.get_task(t.id)
        ok, why = task_is_eligible(full)
        print(('INGEST ' if ok else 'skip   '), full.id, repr(full.name[:50]), '' if ok else why)
"
```

That is the check worth running first. It shows which of your tasks would enter
the index and which would be turned away, before anything is written.

A real backfill, when you are happy with the above:

```bash
cd backend && uv run python -m clickup.sync
```

`CLICKUP_SYNC_ENABLED` is not needed here. It gates only the background poller
inside the API process; the CLI runs a single pass whenever the credentials are
present. Accepted values for it are `1`, `true`, `yes` and `on`, case-insensitive.
Everything else, including a typo, means off, because a mistyped value should not
start an unattended ingest.

### Before you enable the poller

Set `CLICKUP_ALLOWED_LIST_IDS`. Left empty it reads every list, and most of what
closes in a workspace is admin and time tracking. Tier 3's read-only script is
how you find out which lists are worth including.

`/api/health` reports `clickup_sync` as `running`, `enabled-but-stopped` or
`disabled` once the API is up. The middle one is the one to chase: it looks
identical to "off" from outside while documents quietly fail to arrive.

### If something fails

- `relation "ingested_documents" does not exist`: the schema line in tier 2 was
  skipped.
- `401 Unauthorized` on tasks but not on `GET /api/v2/user`: the token is fine
  and `CLICKUP_TEAM_ID` is the problem: it names a workspace that token cannot
  reach. It reads exactly like a bad credential and is not one. `GET /api/v2/team`
  lists the workspaces the token can see.
- Everything skips in tier 2: one of PostgreSQL, Ollama or `auto-embed` is
  missing. The skip reason names which.
- Unit tests suddenly talking to a database: `inventory.dsn()` reads
  `DATABASE_URL`, not `TEST_DATABASE_URL`. Point both at nothing to reproduce a
  clean-runner environment.

## Nothing from ClickUp leaves the machine

Everything the connector brings in is client work, and the rule (ruled
2026-09-06) is that no model outside this machine reads it. That is enforced
by structure, not by a filter:

- The task documents live in `internal_document_chunks` (see `db/internal_document_chunks.sql`),
  apart from `document_chunks`. The ordinary question hands what it retrieves
  from `document_chunks` to Claude to judge; ClickUp text is never in that
  table, so it can never reach that step.
- `/docs` searches ClickUp and Notion documents together; `/clickup` narrows
  the shared table to the ClickUp collection and pipeline. Citations retain
  their connector labels.
- `/docs`, `/clickup`, `/comments` and `/attachment` take the internal path: no
  planner, no evaluator, no web fallback, no keyword expansion through the
  Claude CLI. Retrieval (or the opened file) goes straight to a writer that is
  selected by `LOCAL_GENERATION_BACKEND`: sanitized Claude or Ollama.
- The transcript keeps the rule too. Every turn is stored with the source it
  was asked of, and the history the planner is shown on a later plain question
  in the same conversation is built from corpus turns only. A `/clickup`
  answer never reaches Claude as context, and a turn stored with no source is
  treated the same way.

## One shape for every command

```
/comments   [task link or id]                     question | ["question", "question"]
/clickup    [task link or id]                     question | ["question", "question"]
/attachment [task link or id] [attachment link]   question | ["question", "question"]
```

The task narrows the command to that task and is optional. The attachment
link is optional and only `/attachment` takes one; the other two read what is
indexed, and refuse a link with a message pointing at `/attachment`. The
question is mandatory. A bracketed list of quoted questions gets one answer
each, numbered, on one source list. That list holds one entry per document,
not per passage: a file read window by window yields a passage for every
window that had something in it, and numbering those separately put
twenty-five identical links under one answer (fixed 2026-09-08). A document
keeps its number across questions, so the second answer citing the same file
cites the same marker, and the writer is handed each document once with its
passages together rather than its title and URL repeated per passage. The
parser is `attachments/request.py` for all three, wrapped for the table
commands by `orchestration/local_request.py`.

The browser's composer offers this shape as a form: type `/` to pick a
command, then fill the greyed fields. It assembles exactly this text, so a
command typed by hand and one built in the form are the same request.

## Task documents and `/clickup`

```
/clickup what did the discovery report recommend for lead scoring
/clickup https://app.clickup.com/t/868j1zcc7 what did the report recommend
/clickup 868j1zcc7 ["what was delivered", "what was recommended"]
```

Without a task it reads every task document; with a task link or id it reads
only that task's description and uploaded reports. The narrowing is on the
document's address: everything a task produced shares its URL as the prefix
of `source_path`.

## Task comments and `/comments`

Called `/work` until 2026-09-07. The old name is still accepted, because a
remembered command that stopped being recognised would fall through to the
corpus path and take a question about client work to the planner.

A task's comments are indexed separately from its documents, into `task_comments`
(see `db/comments.sql`), and asked for with a command:

```
/comments what did the client say about the gating requirement
/comments 868j1zcc7 ["what did the client say", "who signed off"]
```

Without the command a question reads the documentation. With it, the question
reads only the discussions and never falls back to the documentation, because
answering "what did she say on the call" out of a HubSpot article would look like
it had worked.

**Why a separate table.** A comment is not the same kind of thing as a document.
An article or a closed task's report answers a question directly; a comment is
metadata about the work. Blended into one corpus, chatter competes with
documentation for every ordinary question.

**One document per task, not per comment.** A single comment is rarely the
answer: "client confirmed Thursday" means nothing without the two either side of
it. The whole thread becomes one markdown document and goes through
`store_markdown`, `chunk_file` and `embed_chunk_file` unchanged. Only the insert
differs. The trade is that one new comment re-chunks that task's thread, which is
cheap because threads are short.

**Checked for every task the poll looks at**, before and regardless of whether
the task is eligible as a document. Two reasons, and both were the point of
building it this way:

- A task can be commented on for weeks while its description never moves. Its
  content hash matches every time, so anything hanging off the document decision
  would never look at the thread again.
- The thinnest tasks are often the ones whose knowledge is entirely in the
  comments. `task_is_eligible` turns those away, correctly, and the discussion is
  still worth having.

The list allowlist does scope comments. That half of the eligibility gate is
repeated deliberately: without it, turning comments on indexes the discussion on
every list in the workspace. A live poll proved it, reading 104 tasks' threads
with the allowlist set to one list.

**Automated comments are dropped.** ClickBot posts progress nags, overdue
warnings and QA handoffs. In a sample of 29 real submission threads it was 191 of
512 comments, so indexing them means a third of the corpus matches on `review`,
`update` and `task`, which is most of what anybody types.
`CLICKUP_IGNORED_COMMENT_AUTHORS` is the list, matched case-insensitively.

**Threads are bigger than they look.** That same sample had a median thread of
about 6,000 characters and a longest of 43,000. One new comment rebuilds the
whole thread, which is the accepted cost of keeping it together. It is not free,
and a very busy task pays it repeatedly.

**Comments are re-read every poll, both kinds of change.** Posting a comment
moves the task's `date_updated`, so a new remark always lands in the poll
window. Editing or deleting one does **not**: both were checked against the live
API and left the timestamp untouched. So each poll also re-reads already-indexed
threads, least-recently-checked first. With `CLICKUP_COMMENT_RECHECK_PER_POLL`
at its default of 0 that is every thread, every poll, so an edit is caught
within one interval just as an addition is. Each re-read is a hash comparison;
an unchanged thread costs the requests and nothing more.

The requests are the cost worth knowing: two per indexed thread per poll (the
task, then its comments), plus one more per thread with replies. Against
ClickUp's roughly 100 a minute, 500 threads is about ten minutes of every
fifteen. Set `CLICKUP_COMMENT_RECHECK_PER_POLL` to spread that over several
polls if the workspace outgrows the interval.

The sweep runs even when the window is empty, which is when it has the most
room. It never moves the cursor, because it is catch-up work beside the window
pass rather than part of it.

**Replies are included.** A thread with replies costs one extra request; a thread
without costs none. A reply is a comment somebody wrote on the task and can carry
the same detail as the thread it hangs off.

Set `CLICKUP_COMMENTS_ENABLED=0` to turn the whole thing off.

### Testing against real threads

An extract of real submissions makes the parts invented data cannot settle
testable: how much of a thread is automated, how big a real thread gets, whether
the floor ever fires. The extract is confidential and is deliberately not in the
repository.

```bash
VAULT_SAMPLES=~/Downloads/ingestion-samples/samples.jsonl uv run pytest tests/test_clickup_comment_samples.py
```

Without it those tests skip, so CI and a fresh clone are unaffected.

## Attachment references and `/attachment`

A task links to documents the corpus cannot hold: a Google Sheet in the
brief, a Loom or a Figma in the thread, a web page somebody pasted, a Drive
file added through ClickUp's picker. Uploaded files are not among them: the
poll downloads, parses and indexes those, and a plain question finds them.
For the external ones the poll keeps a **reference** per link, in
`task_attachments` (see `db/attachments.sql`), keyed on the task, with where
it was found: ClickUp's attachment list, the description, or a comment (with
the comment id).

The diff runs on every visit, in the same scope as comments (allowed lists,
before the eligibility gate): new references are inserted, ones the task no
longer carries get `removed_at`, never a delete, and the weekend sweep forgets
a marked row once it is `CLICKUP_FORGET_REMOVED_AFTER_DAYS` old (90 by default,
0 to keep them forever). Marking earns its keep twice, because a re-upload
revives the row with its original `first_seen` and last month's question still
has an answer, but neither is worth keeping for the life of the database. A
live reference is never forgotten for being old: how long a file has been on a
task says nothing about whether it should stay. Removing an attachment does
not move `date_updated` any more than editing a comment does, so the sweep
covers it: the comment sweep carries the diff along for every task with an
indexed thread, and a second sweep re-reads every other task the table knows.
A thread that could not be fetched leaves comment-found links alone rather than
marking them removed.

**ClickUp Docs** are references too, and never indexed (ruled 2026-09-13): a
Doc is opened live by `/attachment` and read like any other file. A link to
one in a task (`app.clickup.com/<workspace>/docs/<doc>` or `/v/dc/<doc>`, any
page of it) is recorded under the task like any other link; it used to be
dropped with task links as navigation, and its row carries the task id and
the link. Every poll also lists every Doc the token can see through ClickUp's
v3 API, and each Doc no task links gets a row of its own with the link and no
task id (`found_in = 'workspace'`), so a PRD in a folder opens by its link:
`/attachment <doc link> <question>`. A Doc in a list the poll does not read
(`CLICKUP_BLOCKED_LIST_IDS`, or outside `CLICKUP_ALLOWED_LIST_IDS`) is left
out like that list's tasks; one in a folder, a space or the workspace is in
no list and always recorded. A Doc missing from a complete listing
stays openable and counts a miss; it is deleted after three consecutive
misses spanning at least 72 hours, the rule deleted tasks follow (FR-25). A
listing that fails counts nothing. ClickUp answers 403 for a deleted Doc and
a hidden one alike, so the listing is the only reliable signal.
`CLICKUP_DOCS_ENABLED=0` turns the listing off; Docs linked from tasks are
still recorded.

Asking:

```
/attachment https://app.clickup.com/t/868j1zcc7 what does the sheet say about Q3
/attachment https://docs.google.com/spreadsheets/d/... which segments are listed
/attachment 868j1zcc7 3c0bb85f-....xlsx what is the total in column D
/attachment what did the discovery reports say about lead scoring
/attachment 868j1zcc7 ["what is the Q3 total", "which segments were created", "who signed off"]
```

Several questions at once go in a list: square brackets, each question a
quoted string, comma separated, the references outside it. Each attachment is
opened and redacted once, Claude is asked every question against the same
redacted copy, and the answer comes back as one numbered section per question
on a single source list, so every citation marker resolves. A word outside the
list that is not a reference is refused rather than guessed at.

| Given | What opens |
|---|---|
| task only | every reference on that task |
| attachment only | that one |
| both | that one, which must be on that task |
| neither | every reference the Vault holds |

A task is named by its link or its bare id. A bare
id is recognised when it looks like ClickUp's own (`868j1zcc7`: a digit first,
letters and digits, 7 to 12 long), so an ordinary word is never taken for one;
for anything else write `task:<id>` or paste the link. A custom id (`PROJ-12`)
is refused with a message asking for ClickUp's own id, in `/attachment`,
`/clickup` and `/comments` alike: everything is stored and filtered under that
one, so a custom id would narrow to nothing and answer "not in this task". An attachment is named
by its link or its id (`3c0bb85f-....xlsx`), or with `file:<id>`.

A task named in the command is re-read from ClickUp first, so a file attached
after the last poll is on the list. A link the table has never seen is refused,
not fetched. A removed one is refused with the date it went.

Each reference that opens is read like this: fetched (Google Sheets, Docs and
Slides through their export URL when link-shared, Drive files through their
download URL, web pages through trafilatura), parsed (pdf, docx, xlsx, csv,
txt, or the page's text), and **read by the local model**, window by window,
which returns the passages that bear on each question; the local writer
answers from them. Nothing leaves the machine, so nothing is sanitized. The
answer ends with a `Not read:` list naming every reference that could not be
opened and why. Loom and Figma links are kept as references and never opened.

There is no read timeout on this route and no cap on how many references a
question opens. A bare question opens every reference in the workspace, one
local model call per 5,000 characters per question each. The stage line in
the browser shows which attachment is being read and how many remain.

Settings: `ATTACHMENTS_ENABLED`, `ATTACHMENT_READER_MODEL` (the local model
that reads, default the generation model), `ATTACHMENT_WINDOW_CHARS`,
`ATTACHMENT_CONNECT_TIMEOUT_SECONDS`, `ATTACHMENT_MAX_BYTES`,
`ATTACHMENT_ANSWER_MAX_TOKENS`. `/api/health` reports `attachment_reader`
and whether a ClickUp client is configured for verifying a named task live.

## What the poll ingests

**Every upload has exactly one destination** (ruled 2026-09-08). A PDF, a Word
file in any of its Open XML extensions, or a TXT is indexed. Everything else is
recorded in `task_attachments` and opened on demand by `/attachment`. Never
both, never neither: `documents.eligible_attachments` and
`references.references_for` read the same list and split it on the same
`CLICKUP_SUPPORTED_EXTENSIONS`, and a test holds them to it.

Why those three: they are what a consultant's question is answered from, prose
somebody wrote. A spreadsheet, a deck, a screenshot or an export is evidence to
open, not prose to retrieve, and chunking one as prose fills the index with rows
that match nothing. It also matches FR-17, which scopes reports to PDF and DOCX.

| On a finished task | Read by | Indexed as |
|---|---|---|
| the description | ClickUp's markdown | one document |
| uploads: DOCX, DOCM, DOTX, DOTM | `clickup.word`: headings by style, lists with their nesting, tables where they stand, code in a monospace font fenced with its indentation, bold and links | one document each |
| uploads: PDF | `clickup.pdf`: paragraphs rebuilt from wrapped lines, headings from font size and weight, running headers, footers and page numbers dropped, bullets kept; tables are not recovered | one document each |
| uploads: TXT | the shared parser, as text | one document each |
| Google Docs, Slides and Drive files linked from the description or a comment, shared with anyone who has the link | the attachment opener's export, at poll time, re-fetched and hash-compared on every visit like an upload | one document each, under the task's address with `?google=<id>`; the link stays in the reference table for `/attachment` too |
| the comment thread | `clickup.comments` | one document |

**Referenced instead**, for `/attachment` to open on demand: an upload the
index does not take but `documents.reader` can read. Spreadsheets above all,
which is the point of this path: a question about a tracker or a mapping is
answered from the live file rather than from chunks of it, and an XLSX or CSV
opens with its cell locators intact. Decks, emails, RTF, Markdown, JSON, code
and HTML are here too, as are Google Sheets and the links a task carries.

**Neither**, and counted in the poll report: an upload nothing can read.
Images, video, the Word 97-2003 `.doc` and `.odt`. A reference for one of these
would refuse every time it was asked, which is noise in a table whose purpose is
opening files (ruled 2026-09-08). The file is still on the task in ClickUp, and
the report names it so it is not lost silently.

A link is judged differently from an upload. A Loom recording and a Figma
canvas cannot be read either and are still recorded, because the reference is
the only record that they exist (ADR-003). An upload needs no such record: it
is on the task, where anyone can see it.

`CLICKUP_SUPPORTED_EXTENSIONS` splits indexed from referenced, and
`documents.reader.supported()` splits referenced from neither, because it is
the reader `/attachment` would ask. Widening the first moves a type into the
index; widening the second means writing a reader, and the day one lands the
format joins the reference path with no other change.
`CLICKUP_INGEST_GOOGLE_DOCS=0` turns the Google fetch off, and with
`ATTACHMENTS_ENABLED=0` there is no reference path at all, so every unindexed
upload is a real loss and the report counts it.

### The shape of a stored page

Every page the poll stores has the shape of a corpus page, whatever the file
was: `# Task name` from the context header, then `##` and deeper headings,
`* ` and `1. ` lists, pipe tables, fenced code, bold and links. The
header-aware chunker cuts on those headings and carries the heading path into
every chunk, so a table is retrieved with the section that explains it. The
shared parser (`documents/parser.py`, main's copy) used to read Word and PDF
here and flattened both: headings became plain lines, every table in a Word
file was written after the last paragraph, code lost its indentation.
Since 2026-09-08 `clickup.word` and `clickup.pdf` read them instead and the
shared parser is the fallback, taken when a structured read raises and logged
as a warning, so a document that indexed yesterday still indexes today.
A Markdown or HTML upload's own headings sit one level down, so the task name
stays the page's only `#`, as on a corpus page. Nested lists indent three
spaces, the corpus convention. `/attachment` is unchanged: it hands the local
model the file's text and lets it read.

A document the task still carries but the poll could not read this pass, a
private file, an unreadable upload, or one over a size ceiling, keeps its last
indexed version and is counted as skipped. A document the task no longer
carries is removed. An outage, a server error or a dead connection, is neither:
it freezes the cursor and the task is re-read next poll.

## Limits

Sizes are capped by default; counts are not. Every `*_PER_POLL` value and
`CLICKUP_MAX_REQUESTS_PER_MINUTE` read 0 as no limit and default to 0: a poll
looks at every finished task since the cursor, rebuilds every document that
changed, removes every document that disappeared, re-reads every indexed
comment thread, and a command opens every attachment it names and answers
every question it asks. That is the ruling, and it stands.

Sizes are different, because the cost of the pipeline is linear in text and
a stray file can cost hours. Measured on 2026-09-07 on the Intel development
Mac, CPU only (Apple silicon is several times faster on every row):

| Stage | Measured | So 100,000 characters costs |
|---|---|---|
| chunking | about 23 KB/s, about 1,000 characters per chunk | 5 s, about 100 chunks |
| embedding, `qwen3-embedding:4b` | about 3 s per 1,000-character chunk | 5 minutes |
| attachment reader, `qwen3:8b` | one to four minutes per 5,000-character window | 20 to 80 minutes, per question |
| writer, `qwen3:8b` | 32 tokens/s reading the prompt, 4 tokens/s writing | not size-bound |
| parsing PDF, DOCX, TXT, CSV | milliseconds | negligible |

The defaults that follow from that table:

| Variable | Default | What happens over it |
|---|---|---|
| `CLICKUP_MAX_ATTACHMENT_BYTES` | 25 MB | the upload is skipped, warned about, and counted |
| `CLICKUP_MAX_DOCUMENT_CHARS` | 500,000 (about 150 pages) | the description, upload, linked file or thread is skipped, warned about, and counted; what was indexed for it before is kept |
| `ATTACHMENT_MAX_BYTES` | 25 MB | the file is reported as not read, with the reason |
| `ATTACHMENT_MAX_CHARS` | 200,000 (40 windows) | the file is read up to the ceiling and the answer says how much went unread |

Every skipped file appears in the poll report as `files skipped: N`, with the
reason in `report.file_skips`. That covers an unsupported type, a file over
either ceiling, and a file whose bytes are not what its name says. 0 turns a
ceiling off.

The count-shaped bounds still exist, each one env var away:

| Variable | Set it when |
|---|---|
| `CLICKUP_MAX_INGESTS_PER_POLL` | a first backfill of hundreds of documents is taking Ollama away from live answers |
| `CLICKUP_MAX_REMOVALS_PER_POLL` | you want the PRD's FR-25 alarm: refuse to delete more than N in one pass, so a mistyped allowlist cannot empty the corpus |
| `CLICKUP_MAX_REQUESTS_PER_MINUTE` | you would rather stay under ClickUp's ~100/minute than be refused and retried |
| `CLICKUP_COMMENT_RECHECK_PER_POLL` | re-reading every thread every poll costs more requests than the allowance |
| `CLICKUP_MIN_DESCRIPTION_CHARS` | admin buckets like "Meetings & Communication" are crowding real answers |
| `CLICKUP_MIN_COMMENT_CHARS` | one-word threads are being indexed |
| `CLICKUP_MIN_PARSED_CHARS` | scanned PDFs with no text layer are producing near-empty documents |

Timeouts (30s per request, 120s per download, 300s per chunking run) and the
three-attempt retry are not limits on what gets ingested and are kept; without
them a dead connection hangs forever.

## Reading a file on demand

`/attachment` does not chunk, embed or index. It fetches the file, gets the
text out, and puts that text in front of the local model with the question.
`documents.reader` is that read and the only one: before it, the office formats
went through `documents.parser` and the text-shaped ones through
`clickup.readers`, so two places decided what "readable" meant and they had
drifted.

| Format | Read by |
|---|---|
| pdf, docx, docm, dotx, dotm, xlsx, xlsm, csv, txt | `documents.parser`, main's file, called and not changed, so a citation still reads `p. 3` or `Sheet1!B14` |
| md, json, jsonl, logs, yaml, toml, ini, xml, html, and code | `documents.text` |
| rtf | `documents.text`, control words stripped, escapes turned back into characters |
| pptx, pptm | `documents.slides`, one section per slide with its speaker notes |
| eml | `documents.mail`, the headers a person reads, the body, and the names of the files attached to it |

Binary formats are out by the same ruling that keeps them out of the reference
table. The magic number is checked first for every format that has one, because
a download is bytes a server returned for a URL with nobody watching: a
sign-in page served for a `.pdf` link is refused rather than parsed.

## Removing what ClickUp no longer has

The poll cannot do this on its own. It only sees tasks the listing returns, and
a deleted task is never listed again, so its documents, its comment thread and
its references would sit in the index forever, retrievable and citable for work
nobody can open. `clickup/cleanup.py` is the other half:

    python -m src.clickup --cleanup

It walks every task the index holds something for and asks ClickUp whether the
task is still there. The poll loop runs it in the same weekend window the
corpus refresh uses, once per day of it: it costs a request per known task, and
that work should not compete with a consultant on a client call. A deleted task
stays deleted, and the 72-hour rule means the earliest a removal can happen is
the third weekend day it is seen missing, whatever the cadence.

The window is shared rather than duplicated (`REFRESH_DAYS`,
`REFRESH_START_HOUR`, `REFRESH_END_HOUR`), because two schedules that only
happen to agree is how they stop agreeing. Which day it last ran is remembered
in the cursor table, not in a variable, so the reload that happens every time a
file is saved does not mean the sweep never runs.

**Only a 404 is evidence.** A 401 or 403 means the token lost access, which is
what happens when somebody moves a task between workspaces and says nothing
about whether it exists. A 5xx, a timeout or a dead connection is an outage.
Those are counted as failures in the report and change no counter, so an
afternoon of ClickUp trouble cannot empty anything. A task that answers has its
counters cleared.

**Both conditions, never either** (FR-25). Three consecutive confirmed misses
*and* at least 72 hours since the first one. Three misses inside one afternoon
is evidence that one afternoon went badly. `first_missing_at` is stamped on the
first miss and never moved, so the window measures from when the task vanished
rather than from when it was last noticed. The counters live on the same
inventory columns the corpus sweep uses.

**One sweep cannot empty the index.** If a pass would remove more than
`CLICKUP_MAX_DELETE_FRACTION` of the tasks it knows about, it removes nothing
and logs an error. A token that lost its workspace answers 404 for everything,
and the right response to that is to stop and be seen.

**A confirmed-gone task is removed outright**: its chunks, its comment thread,
its references and its inventory rows. Marking a row is how a file a *live*
task stopped carrying is recorded, so an answer can say it was removed on the
3rd; a task ClickUp no longer has is a different thing, and rows about it can
only surface as references to work that does not exist. The removal is logged
naming every document that went, because a consultant who cited one of them
last week will ask.

`CLICKUP_CLEANUP_ENABLED=0` turns the whole thing off and the index keeps
whatever it holds.

## Known limitations

- **Custom fields and native fields are rendered; watchers, emails and
  dependencies are not.** Since 2026-09-15 `fields.py` renders the custom
  fields (never `Access & Credentials`, never a formula), and since
  2026-09-22 `native.py` renders assignees, priority, tags, the created, due
  and closed dates, estimated and logged hours, and checklists as a ticked
  section under the description. Watchers are the account side and did no
  work; emails travel to the model on every answer for nothing. Linked tasks
  and dependencies are still not read.
- **The evidence tier is a rule, not a judgement.** `quality.py` scores each
  thread on the guide's four axes with word lists and regexes, because the VM
  runs no model that could read a thread. It is stingy with `high` on
  purpose; a terse real record lands in `medium` or `low` and is labelled,
  not lost. Its thresholds have not been checked against a held-out set,
  because none exists for this.
- **The gateway serves no attachments.** Uploads named in a comment ("see
  RCM.zip") count as artifacts in the evidence score, but nothing can be
  downloaded or opened through the gateway, so the guide's "correlate
  filenames with the task's attachments" waits on the mirror carrying them.
- **ClickUp Docs pages are not read.** A link to a Doc in the same workspace is
  navigation to the connector (`EXCLUDED_PROVIDERS`), so text written only in a
  Doc is not searchable.
- **A task the token loses access to stays in the index.** A 401 or 403 is not
  evidence that work was deleted (FR-25), so a task somebody moved to a space
  the token cannot see keeps its documents until someone removes it by hand.
  Deliberate, because treating it as a deletion would let one revoked token
  empty the index, but it means restricting a task in ClickUp does not
  restrict it here.
- **A file edited in place is noticed when its task changes.** An upload is
  re-read when the poll sees the task move in ClickUp. Removing or adding a
  file moves it, as tested live; ClickUp's own version history on one
  attachment id has not been tested. Linked Google files are re-read every
  poll whether their task moved or not.
- **Keyword search is English.** The full-text column uses the `english`
  configuration, so Arabic text is found by meaning only.
- **A PDF's tables come out as lines of words.** The reader recovers
  paragraphs and headings from position and font, not columns; a table in a
  PDF is indexed as its rows run together. A scanned PDF with no text layer is
  still refused. Word tables are fine: they are structure, not layout.
- **Code in a Word file is recognised by its font or style, not its content.**
  A block pasted in the body font is indexed as prose. Headings in a document
  written without styles are guessed from short all-bold lines.
- **A private Google file cannot be opened.** The Vault holds no Google
  credential, so a Sheet restricted to the company domain answers with a
  sign-in page and the route says so. Link-shared files work. A read-only
  service account would close this and is procurement, not code.
- **An image, a video or a legacy Word file reaches nothing.** A png needs OCR
  and a webm needs speech-to-text, both projects rather than readers, and the
  Word 97-2003 `.doc` is an OLE container that would need LibreOffice on the
  machine. `.odt` is the one cheap gap left: a zip like the others, with the
  text in `content.xml`. Until then the poll neither indexes nor references
  these and the report names each one.
- **No review gate.** FR-19 wants a human to approve a document before it joins
  the index. This writes directly. The gate belongs in the Vault UI and is not
  built.
