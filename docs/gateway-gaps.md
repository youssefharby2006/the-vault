# What the gateway does not serve

Measured against the live mirror on 2026-09-22 from the backend container.
Every "missing" below was probed, not assumed: an endpoint that answers 404,
or a key absent from the payload.

## The gateway in one paragraph

ClickUp hands out no read-only tokens, so the team runs a mirror that holds a
copy of the workspace and serves it over the tailnet. The Vault talks only to
that mirror and holds no ClickUp credential, which is what makes a write
impossible rather than merely forbidden. The copy refreshes nightly.

## What it does serve

| | |
|---|---|
| Tasks | 6,160 |
| Comments | 14,053 |
| Lists | 211 |
| Custom field definitions | 2,795 |
| Last refresh | 336 s, 455 calls |

Task listings carry status, dates, assignees, tags, priority, times and custom
fields. Task detail adds ClickUp's own `raw` object. Comments arrive with
their threaded replies already attached, which is the thing a direct ClickUp
crawler most often gets wrong: replies live behind a separate endpoint there,
and missing them costs about a third of every conversation.

Endpoints confirmed working: `/health`, `/api/me`, `/api/stats`,
`/api/spaces`, `/api/folders`, `/api/lists`, `/api/tasks`, `/api/tasks/{id}`,
`/api/tasks/{id}/comments`, `/api/search`.

---

## Missing, in order of what it costs us

### 1. Attachments. Nothing at all.

- `GET /api/attachments` answers **404**
- `raw` on a task detail has **no `attachments` key**
- comment objects have **no `attachments` key**

**What it costs.** Uploaded files are never indexed: no PDF, Word, or
spreadsheet on a task reaches the corpus. The connector has readers for all of
them (`clickup/pdf.py`, `clickup/word.py`, `documents/reader.py`) and they sit
dormant on this path. The ingestion guide is blunt that this is the expensive
gap: "Attachments, not Google links, are the main artifact carrier", and it
warns that an extractor which ignores them "will conclude that evidence-rich
threads have no evidence".

Links a task carries are still recorded and still openable by `/attachment`.
It is uploads specifically that are invisible.

### 2. ClickUp Docs. Nothing at all.

`GET /api/docs` answers **404**.

**What it costs.** Docs were ruled never to be indexed, so the corpus loses
nothing. What is lost is the reference row that made a Doc openable by link,
and the listing that the three-misses deletion rule depends on. That code only
works against ClickUp's own API.

### 3. `markdown_description` is absent.

A task detail carries `text_content` and `description`, both flattened. There
is no markdown version.

**What it costs.** A brief written with headings, lists or a table arrives as
one flat block, so the chunker cannot split it on its own structure the way it
does for every other source. The connector prefers `markdown_description` when
it exists and falls back to flattened text, so this degrades quietly rather
than breaking.

### 4. Comment rich-text blocks are absent.

A comment is `{id, task_id, parent_id, user_name, is_bot, date, text,
replies, resolved}`. There is no `comment` block array.

**What it costs.** A link pasted as a card, or applied to a run of text, lives
only in those blocks and never appears in the flattened text. The connector
has code to recover exactly those (`model._block_links`, added after a live
miss on 2026-09-07) and it can do nothing here. Some artifacts a thread points
at are therefore invisible to the reference sweep.

### 5. Per-person time entries. No endpoint.

`GET /api/time_entries` answers **404**. Task totals (`time_spent`,
`time_estimate`) are served and are indexed.

**What it costs.** "How long did this take" is answerable; "who spent it, and
when" is not. The guide points at `/team/{id}/time_entries` for that.

### 6. No "changed since" filter.

Paging is `limit` and `offset` only. There is no way to ask for what changed.

**What it costs.** Every pass lists the whole workspace, which takes minutes.
The cursor is advisory rather than a guarantee that nothing was missed. Two
mitigations exist: the poll skips entirely when the mirror is still serving
the snapshot the last complete poll read, and a listing starts a day before
the cursor so a task edited mid-crawl is not stepped over.

### 7. `limit` above 500 returns an empty page.

Not an error and not a clamp: zero rows, silently. Every request clamps to 500,
because the failure mode is a backfill that reports success and indexes
nothing.

---

## Present but unused

`raw` also carries `checklists` (now indexed), `dependencies`, `linked_tasks`,
`watchers`, `creator`, `points`, `custom_id`, `locations` and `date_done`.
Watchers and dependencies were deliberately left out. The rest is available
whenever there is a reason to want it.

---

## Not the gateway's doing

These are ours, listed so the gaps are not confused with each other.

- **Evidence tiers are unvalidated.** Threads are scored by rule into high,
  medium and low, and no labelled set exists to check the rule against.
- **`restricted` is a label only.** Scitecs Operations content is marked and
  nothing filters on it yet, which is what FR-28 defers.
- **The parse-time credential filter the guide asks for is not built.** Ruled
  on 2026-09-16 that chunks are stored raw and sanitized at generation. The
  deviation is owed to the guide's owner.
- **Short client codes** were leaking to the writer. Closed on 2026-09-22 by
  reading the label the page already carries (`Folder:`, `End Client:`,
  `Agency:`), so no dictionary has to be maintained.

---

## Worth asking the gateway's owner

1. **Will attachments be served?** Even filenames and ids, without bytes,
   would let a thread's artifacts be correlated. This is the one gap that
   costs real knowledge.
2. **Can `markdown_description` be included** on task detail? It exists in
   ClickUp's own payload.
3. **Can comment rich-text blocks be included**, or the URLs extracted from
   them? Links pasted as cards are invisible today.
4. **Are Docs planned?** Only the reference and deletion paths need them.
