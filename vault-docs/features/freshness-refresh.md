# Weekend freshness sweep

Tier 2. Built, off unless `REFRESH_ENABLED=1`.

Keeps the indexed corpus current: one conditional request per document, the
content hash as the decision, re-embed only what changed, and a deletion policy
slow enough that an outage at the source cannot empty the index.

Code: `backend/src/refresh/`. Requirements: FR-22 to FR-25.

## When it runs

`refresh/schedule.py` runs one pass per day on the configured days, default
`REFRESH_DAYS=4,5` (Friday and Saturday; Monday is 0), inside
`REFRESH_START_HOUR` to `REFRESH_END_HOUR`.

The scheduler remembers the day it last swept in the `sync_cursors` table, not
in memory. The backend runs under `uvicorn --reload` in development, so an
in-memory marker reset on every file save and started a fresh full pass each
time the window was open.

The same window also runs the ClickUp and Notion cleanups and the session and
rate-limit purge, once per day of it, remembered in the cursor table so a
reload does not repeat or skip it.

## What one pass does

Per document, in `refresh/sweep.py`:

```
conditional GET
  304                      -> nothing to do, record the check
  404 or 410               -> count it; delete only once the policy is met
  5xx, timeout, empty body -> count it as an outage, never as a deletion
  200                      -> extract, hash, compare
       same hash           -> the headers lied, record and move on
       new hash            -> store, chunk, embed, replace atomically
```

Three rules the code is shaped around:

- **The hash decides, not the headers.** A fresh `Last-Modified` on identical
  text is common and must not cost a re-embed. A sitemap `lastmod` is a hint,
  not proof.
- **An outage is never a deletion.** A 5xx or a timeout increments a failure
  counter and changes nothing else.
- **Deletion is slow and bounded.** Three confirmed misses spanning at least 72
  hours before one document is soft-deleted, and a pass that would remove more
  than 5 percent of a collection removes nothing and says so.

Almost every stage is borrowed: extraction and storage from the ingestion
pipeline, chunking and embedding from the same functions the connectors use,
and `replace_file_into_db` for the atomic per-document swap. What is new here
is the decision, the counters and the safety rails.

A pass has no document ceiling: it re-indexes everything that changed and stops
when the window closes. Nothing is lost when it stops, because candidates are
ordered least-recently-checked first.

## Stopping cleanly

Both the sweep and the connector polls run on worker threads, which an asyncio
cancel cannot reach. Each gets a `threading.Event` from its loop and checks it
between documents, between tasks and between embedded chunks
(`embed_chunk_file(stop=...)` raises `EmbeddingStopped`, which is neither a
failure nor recorded as one). A stopped pass does not mark its day swept and a
stopped poll freezes its cursor, so the next process resumes where this one
stopped. A page interrupted mid-embed keeps its old chunks, because the swap
happens only after every chunk is embedded.

Measured: a reload went from 120 seconds to about 2.5 seconds.

## Priming

The HubSpot corpus was bulk-loaded from pre-computed embeddings, a path that
wrote `ingestion_manifest` but never `ingested_documents`. `refresh/backfill.py`
builds those rows from what is already indexed, because `source_path` for those
documents is the URL. It invents nothing and deliberately sets no content hash.

The corpus was primed on 2026-09-01: all 2,107 documents carry a hash, so a
weekend pass costs one conditional request each and re-embeds only what
changed. Three consecutive passes over the same documents settled at zero
writes.

Priming records the hash and leaves the chunks alone, which assumes they still
match the page. Anything HubSpot edited between the 2026-08-13 scrape and the
priming run is not noticed until it changes again.
`REFRESH_REINDEX_UNPRIMED=1` is the deliberate and far more expensive
alternative.

## Operator commands

```bash
# from backend/, with PYTHONPATH=src
python -m src.refresh --status        # what the inventory knows, read-only
python -m src.refresh --report        # how the last pass went, read-only
python -m src.refresh --report --window-hours 168
python -m src.refresh --collection hubspot_docs --max-checks 50 --max-reindex 5
python -m src.refresh.backfill        # build inventory rows for a bulk-loaded corpus
```

`--status` and `--report` change nothing and are safe at any time.

## Watch out

- **With `REFRESH_ENABLED=0` nothing in this window runs**, including the
  ClickUp and Notion cleanups and the session and rate-limit purge. Those
  tables then grow without bound.
- **ClickUp is not swept by this pass and should not be.** Its freshness comes
  from its own poll; the sweep is for documents with a public URL and HTTP
  validators.
- `REFRESH_ENABLED=1` is set in `.env`, which is gitignored, so a fresh clone
  starts with the sweep off.
