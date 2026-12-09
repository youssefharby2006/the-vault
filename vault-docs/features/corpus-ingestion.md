# Corpus ingestion and storage

Tier 1. Partial: the pipeline is complete, but the script that originally built
the HubSpot corpus is not in the repository.

Code: `backend/src/ingestion_pipeline/`, `backend/src/hubspot_scraper/`,
`backend/src/db/`.

## What is stored

| Collection | Table | Contents |
|---|---|---|
| `hubspot_docs` | `document_chunks` | HubSpot knowledge base and developer documentation, around 2,100 documents and 16,000 chunks |
| `external_evidence` | `document_chunks` | Public pages behind an external answer, indexed after the answer |
| `clickup_internal` | `internal_document_chunks` | ClickUp task pages and indexed uploads |
| `notion_internal` | `internal_document_chunks` | Notion pages and their uploads |
| `clickup_comments`, `notion_comments` | `task_comments` | Discussion threads |

Every vector column is `halfvec(2560)` with an HNSW cosine index, beside a
generated English `tsvector` with a GIN index. `halfvec` is used because HNSW
caps plain `vector` at 2,000 dimensions and the embedding is 2,560.

## The pipeline

One document at a time, each stage reading one named file and writing one named
file, each document locked.

| Stage | Code | Notes |
|---|---|---|
| Discover | `hubspot_scraper/discovery.py` | Topic pages plus the knowledge base sitemap |
| Fetch and extract | `hubspot_scraper/extraction.py`, `ingestion_pipeline/scrape.py` | HubSpot pages: `#post-body` to Markdown with BeautifulSoup and markdownify. Arbitrary web pages: trafilatura, with public-host checks against SSRF |
| Clean | `preprocess_markdown.py` in both packages | Two deliberately different passes, because the two sources need different cleaning |
| Chunk | `ingestion_pipeline/chunk.py` | Shells out to the Node CLI `auto-embed`. Header-aware. Size and overlap are that tool's defaults and cannot be set from Python |
| Embed | `ingestion_pipeline/embed.py` | One Ollama call per chunk, no batching. Accepts a `stop` event so a reload can interrupt it |
| Load | `ingestion_pipeline/load_embeddings.py` (`replace_file_into_db`) | Delete plus insert in one transaction, per document, so a document is never half-replaced |
| Inventory | `ingestion_pipeline/inventory.py` | One row per document in `ingested_documents` |
| Lock | `ingestion_pipeline/locks.py` | A per-document lock file, so two writers never interleave |

The canonical content hash is `content_hash` in
`ingestion_pipeline/document.py`. It folds whitespace class, because
knowledge.hubspot.com serves the same article with U+0020 or U+00A0 in the same
position depending on which render answers, and 8,079 of 16,155 chunks carry at
least one. `refresh.fetch.content_digest` delegates to it rather than defining
a second: two functions that only happened to agree is how they stopped
agreeing.

## The document inventory

`ingested_documents` is the ledger every source shares, and the only thing the
weekend sweep reads.

| Column | Purpose |
|---|---|
| `collection`, `source_path` | Primary key |
| `document_key`, `source_url`, `title` | Identity and display |
| `content_hash` | The change decision. Empty means unprimed |
| `chunk_count` | How many rows this document produced |
| `origin` | Which pipeline maintains it, which routes a refresh to the right extractor |
| `sensitivity` | `public`, `internal`, `restricted` or `boilerplate` |
| `etag`, `last_modified` | Validators, stored as raw header text and echoed verbatim |
| `first_seen`, `last_indexed`, `last_checked` | Checked and unchanged is not the same as never checked |
| `consecutive_failures` | A 5xx or timeout is an outage, never a deletion |
| `consecutive_missing`, `first_missing_at` | A 404 is evidence, not proof |
| `status` | `active` or `soft_deleted` |

`sync_cursors` in the same file holds each loop's position and the day it last
swept.

## External evidence

After an answer that used the web, `ingestion_pipeline/service.py` indexes the
pages behind it. What is stored is the page's own extracted text, never a
model's paraphrase of it, so a citation resolves to words the page contains.
Summarising each page was tried and removed: the summary was written for one
question but stored under a key derived from the page, so a second question
overwrote the first.

`ingestion_pipeline/provenance.py` admits only `FETCHED` documents. `GENERATED`
is refused and `UNDECLARED` is treated as generated, because the safe reading
of silence is the pessimistic one. The guard sits at the ingestion boundary
rather than inside any one feature, so a feature written next year cannot
bypass it.

A URL already anywhere in the index is skipped before anything is fetched. A
document that fails a stage is reported and skipped; the rest of the request
continues.

## Schema management

`backend/src/db/migrate.py` runs on every start, from `entrypoint.sh`, and is
also usable by hand:

```bash
# from backend/
python -m src.db.migrate
```

It applies `inventory.sql`, `attachments.sql`, `auth.sql` and
`conversations.sql` always, in that order because `conversations` references
`users(id)`, and `comments.sql` plus `internal_document_chunks.sql` only when
`document_chunks` already exists, because those two need pgvector.

`chunks.sql` is deliberately not in that list. It is the corpus schema, it
needs the extension, and it is applied by Postgres initdb on a fresh volume.
Every file is idempotent, and CI applies them twice to prove it.

`ops/deploy.sh` additionally runs a numbered-migration mechanism over
`db/migrations/`, recording applied filenames in PostgreSQL so a rollback never
reruns one. It is effectively empty today.

## Loading a prepared corpus

The repository ships pre-embedded chunks:

```bash
cd backend && uv run --no-project --with 'psycopg[binary]>=3.2' python -m src.db.load_embeddings
```

In the container, `entrypoint.sh` runs the same loader over
`/app/json_embeddings` on every start. The loader upserts, so rerunning it is
safe and repairs a partially loaded database.

## Watch out

- **The script that built `hubspot_docs` is not in the repository.** The corpus
  moves between machines as a `pg_dump`. Rebuilding from scratch means
  reconstructing that step.
- **`db/reindex_embeddings.py` is inconsistent with ingestion**: it adds a
  leftover `search_document:` prefix and zero-pads vectors. Do not run it
  without fixing it first.
- **Chunking depends on a Node CLI.** `auto-embed` must be on PATH for
  ingestion, and its defaults decide chunk size and overlap.
- No tests cover `hubspot_scraper/`, `db/load_embeddings.py` or
  `db/reindex_embeddings.py`.
- `ingestion_manifest` is written by the loader and read by nothing.
