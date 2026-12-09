# Combined Notion and ClickUp ingestion and `/docs` retrieval

Status: Core implementation completed on `feat/unified-docs-search`. Deployment
instructions are in [docs-command-rollout.md](docs-command-rollout.md). The live
application database has not been migrated. Conversational query resolution and
reranking remain optional follow-up work.

## Objective

Provide a `/docs` command that searches indexed Notion and ClickUp documents together and returns a grounded answer with the best matching documents cited. Keep `/notion` and `/clickup` available for searches restricted to one connector.

Use the existing shared ingestion and retrieval components. Rename the shared document table to describe its contents accurately, add explicit connector provenance, and extend the existing search route.

## Baseline before this change

Before this change, the application already stored Notion and ClickUp document chunks in the same PostgreSQL table. Their separation was through the `collection` column, not separate document tables.

| Content | Existing table | Default collection |
|---|---|---|
| ClickUp documents | `clickup_chunks` | `clickup_internal` |
| Notion documents | `clickup_chunks` | `notion_internal` |
| ClickUp comments | `task_comments` | `clickup_comments` |
| Notion comments | `task_comments` | `notion_comments` |
| General documentation corpus | `document_chunks` | Other collections |

Collection names are configurable. Implementation and migration must use verified deployment mappings rather than assume that every deployment uses these defaults.

Evidence in the code:

- [ClickUp configuration](../backend/src/clickup/config.py) and [Notion configuration](../backend/src/notion/config.py) select the same document-table key.
- [The shared row writer](../backend/src/ingestion_pipeline/load_rows.py) maps that key to `clickup_chunks`.
- [API startup](../backend/src/api.py) creates separate collection-filtered retrievers for `/clickup` and `/notion`.
- [ADR-005](adr/ADR-005-notion-connector.md) describes the shared-table design and the older branch that used separate Notion tables.

These findings describe the baseline checkout. The deployed database has not been inspected. If it still contains a legacy `notion_chunks` table, inspect its schema and contents and prepare a separate, verified data migration before applying this plan.

## Proposed architecture

```mermaid
flowchart TD
    C[ClickUp connector] --> W[Shared chunking, embedding, and row writer]
    N[Notion connector] --> W
    W --> T[(internal_document_chunks)]
    Q[Question and command] --> S[Resolve source and document scope]
    S --> H[Semantic and keyword retrieval]
    T --> H
    H --> F[Combine rankings and select passages]
    F --> A[Configured internal-document answer route]
    A --> R[Answer and document citations with connector labels]
```

Keep the connectors' fetching, eligibility rules, cursors, locking, stale-write protection, and cleanup behavior separate. Both use the same document-storage contract; they do not need a single synchronization process.

## Storage changes

### Rename the shared document table

Rename `clickup_chunks` to `internal_document_chunks`. Introduce a neutral application table key, `docs`, that maps to this physical table.

Renaming the existing table preserves its rows, embeddings, constraints, and indexes. Index and constraint names may retain their old prefix initially; cosmetic renaming is not required for the feature.

Keep `document_chunks` as the general documentation corpus. For the smallest first release, also retain `task_comments` and `task_attachments`. Those tables already serve both connectors, but renaming them is not required for document search.

### Add explicit provenance

| Field | Purpose |
|---|---|
| `source_pipeline` | Ingesting connector: `clickup` or `notion` |
| `collection` | Configured dataset grouping |
| `source_path` | Stable source-document identity |
| `chunk_id` | Chunk identifier within its collection |
| `content` | Searchable passage |
| `embedding` | Vector for semantic search |
| `search_vector` | PostgreSQL full-text search representation |
| `metadata` | Title, source-specific identifiers, and other context |

Add `source_pipeline` initially as nullable, backfill it, and then enforce the final contract:

```sql
source_pipeline text NOT NULL
    CHECK (source_pipeline IN ('clickup', 'notion'))
```

Backfill from `ingested_documents.origin`, joined on `(collection, source_path)`. For unmatched rows, use verified collection mappings and inspect conflicting or missing provenance before enforcing the constraint. Do not assign a blanket ClickUp default.

Keep the existing `(collection, chunk_id)` primary key. Require the configured connector collections to remain distinct. `collection` identifies the dataset; `source_pipeline` identifies the connector that ingested it. A linked file ingested through ClickUp is therefore labelled `clickup`, regardless of the file's hosting service.

Preserve existing embeddings if their model and dimensions are compatible. Renaming the table and adding provenance do not require re-chunking or re-embedding.

## Ingestion and cleanup changes

Both connector configurations should select `DOCUMENT_TABLE = "docs"`. Their existing `ORIGIN` values supply trusted provenance to the shared writer:

```python
write_rows(
    embedded_path,
    dsn,
    table="docs",
    collection=config.COLLECTION,
    source_path=document.source_path,
    source_pipeline=config.ORIGIN,
)
```

The document writer should:

1. Validate the connector value and its configured collection.
2. Validate that every loaded row matches the supplied collection and source path.
3. Attach the trusted `source_pipeline` value to each row.
4. Replace the document's previous chunks using the existing single transaction.
5. Preserve the existing inventory recording and retry behavior.

Document deletion and replacement should scope by `source_pipeline`, `collection`, and `source_path`. Update both connectors' deletion, pruning, and cleanup callers so one connector cannot remove the other's documents.

The SQL builders in [load_embeddings.py](../backend/src/ingestion_pipeline/load_embeddings.py) also serve `document_chunks` and `task_comments`. Add an explicit document-store variant or capability for the provenance column; do not add it unconditionally to SQL for tables that do not have it.

Keep `ingested_documents.origin` consistent with chunk provenance. A broader inventory-schema rename is unnecessary for this feature.

## Command behavior

| Command | Scope |
|---|---|
| `/docs <question>` | Both configured document collections |
| `/clickup <question>` | ClickUp documents only |
| `/notion <question>` | Notion documents only |
| `/docs <task reference> <question>` | The named ClickUp task's indexed documents |
| `/docs <page reference> <question>` | The named Notion page's indexed documents |

Reuse the existing optional-reference and multiple-question grammar. Keep the current single task/page restriction for the first release.

`/docs` searches content already indexed by the connectors. It does not automatically ingest new resource types, search comment threads, or open unindexed linked files. Existing ingestion eligibility and resource coverage remain the bounds of its search.

## Search and retrieval

### 1. Resolve the scope before searching

Register `docs` as an internal table source. Construct an explicit list of allowed connector/collection pairs from configuration:

```text
/docs:    (clickup, CLICKUP_COLLECTION), (notion, NOTION_COLLECTION)
/clickup: (clickup, CLICKUP_COLLECTION)
/notion:  (notion, NOTION_COLLECTION)
```

Apply the same scope to both semantic and keyword SQL. Bind filter values as parameters and keep table identifiers restricted to the existing trusted registry. Do not remove all collection filtering, which would automatically expose future datasets through `/docs`.

When a task or page is supplied, reuse the canonical source-prefix filter to include that entity's indexed document and file rows.

### 2. Embed the question once

Generate one query embedding per question using the model compatible with both sources' stored vectors. Validate embedding-model compatibility during migration; equal dimensions alone do not establish compatibility.

Keep generic query expansion disabled for the initial `/docs` route, consistent with the existing internal-document retrievers.

### 3. Search both sources semantically

Run one vector-similarity query against the allowed rows in `internal_document_chunks`. Rank passages by cosine distance to the query embedding and retrieve a candidate pool.

This finds conceptual matches when the prompt and documents use different wording.

### 4. Search both sources by keywords

Run PostgreSQL full-text search over the same allowed rows using the existing `search_vector`, `websearch_to_tsquery`, and `ts_rank_cd` approach.

This complements semantic retrieval for document terminology, names, titles, and phrases. Full-text search is not a guarantee of exact matching for arbitrary punctuation-heavy identifiers; evaluate those queries explicitly.

### 5. Fuse the global rankings

Use the existing weighted reciprocal rank fusion across the semantic and keyword candidate lists:

```text
fusion_score = dense_weight / (rrf_k + semantic_rank)
             + sparse_weight / (rrf_k + keyword_rank)
```

Ranks start at one; a missing entry in either list contributes zero for that component.

Start with the current settings: 30 candidates per search, semantic weight 0.8, keyword weight 0.2, and `rrf_k = 60`. These are initial settings to evaluate, not a claim that they are optimal for the combined corpus.

Each search ranks the combined corpus before fusion. Do not concatenate two separately fused connector result lists or impose a fixed Notion/ClickUp allocation. Relevant results from either connector should be able to occupy the final list.

Fix fusion identity before enabling this route. It currently keys results by `chunk_id` alone; use `(collection, chunk_id)` so identical IDs in different collections cannot overwrite each other. Carry this identity through any downstream chunk deduplication.

### 6. Select passages and expose matching documents

Start with eight final passages, matching the existing local-search default. Reuse the retriever's preference for two passages per document, including its existing relaxation when other documents cannot fill the result set. Preserve the existing exception for explicitly scoped searches.

Return a deduplicated document list in order of its first selected passage, with each document's title, URL, and connector label. This is a chunk-based retrieval ranking grouped into documents; it is not a separately trained document-ranking model.

If evaluation later shows that relevant documents are missed or ordered poorly, evaluate a larger candidate pool and a reranking stage. A new reranker is not required for the first release.

### 7. Generate the answer from retrieved evidence

Reuse the existing internal-document route:

```text
Command parsing -> question splitting -> scoped retrieval -> answer generation
```

Update `LocalAnswerNode.where_for()` so `/docs` refers to Notion and ClickUp documentation, including its insufficient-evidence response.

The current implementation supports sanitized Claude or Ollama through `LOCAL_GENERATION_BACKEND`. Preserve that configured path and its sanitization behavior; older comments describing an Ollama-only route do not fully describe the current code. Do not send `/docs` through the general corpus planner, evaluator, or web fallback.

Reciprocal rank fusion scores are relative ranking scores, not confidence values. Evaluate relevance on this corpus rather than copying the existing HubSpot semantic threshold. Include unanswerable questions and keyword-only relevant results in that evaluation. Until a suitable relevance gate is calibrated, preserve the existing answer rules requiring the writer to acknowledge when evidence is insufficient.

### Vector-index recall

Keep the existing HNSW and full-text indexes initially and measure query plans, latency, and recall on representative data. Compare approximate search against an exact-search baseline for scoped queries.

With approximate indexes, filtering can reduce the returned candidate count. pgvector supports iterative scans starting with version 0.8.0; check the installed version before enabling them. Consider partial indexes only if measurement shows that source-filtered searches need them.

Reference: [pgvector filtering and iterative scans](https://github.com/pgvector/pgvector#filtering).

## Prompt context and conversation history

For the first release, semantic and keyword retrieval use the current question, including context explicitly written in that message. Existing question splitting can preserve named context within that message.

Follow-up references such as "Which document explains that process?" require additional work. The current internal commands do not automatically receive conversation history.

If conversational retrieval is required, add a bounded query-resolution step using authorized turns from the current conversation and the configured internal sanitization/model path. Preserve the original question for answering and use the resolved question for retrieval. Continue excluding internal-document turns from the general corpus planner's history.

## Provenance in citations

Carry `source_pipeline` through the complete response path:

```text
SQL row -> RetrievedChunk -> Evidence -> sources event
        -> saved conversation -> frontend citation
```

Keep the existing `source="internal"` category and add connector provenance separately:

```json
{
  "id": 1,
  "title": "Client onboarding checklist",
  "source": "internal",
  "source_pipeline": "notion",
  "url": "https://www.notion.so/..."
}
```

Render a Notion or ClickUp label beside each document citation. Preserve the field in streaming responses and saved conversations. Legacy conversation records without provenance should remain readable.

Ensure citation deduplication does not silently discard connector provenance when equivalent documents are encountered through more than one source.

## Implementation locations

| Area | Main files | Change |
|---|---|---|
| Schema and startup | `backend/src/db/internal_document_chunks.sql`, `backend/src/db/migrate.py`, database initialization configuration | Rename shared table, add/backfill provenance, update initialization and legacy migration paths |
| Connector configuration | `backend/src/clickup/config.py`, `backend/src/notion/config.py` | Select neutral `docs` table key |
| Ingestion and cleanup | Both connectors' `sync.py` and `cleanup.py`, `backend/src/ingestion_pipeline/load_rows.py`, `load_embeddings.py` | Pass provenance; validate and scope writes/deletes |
| Retrieval | `backend/src/retrieve/hybrid_retriever.py`, `model.py` | Combined scope, composite result identity, provenance in results |
| Command routing | `backend/src/orchestration/commands.py`, `local_request.py`, `backend/src/tools/vault_search.py`, `backend/src/api.py` | Register `/docs`; wire retriever lifecycle and optional references |
| Answer and citations | `backend/src/orchestration/nodes/local_search.py`, `local_answer.py`, `answer_per_query.py`, `backend/src/LLM/model.py` | Combined-source wording and provenance propagation |
| Frontend | `frontend/src/lib/commands.ts`, `lib/api.ts`, `lib/conversations/types.ts`, `lib/conversations/api.ts`, `components/chat/ChatMessage.tsx` | Command menu, response parsing, persisted-source parsing, citation labels |

Audit all remaining hard-coded `clickup_chunks` references, including scripts and integration tests, before cutover.

## Migration and rollout

Prefer a coordinated maintenance deployment for this small rename rather than dual writes or a second document table.

1. Inspect the actual schema, configured collections, embedding models, provenance coverage, and row counts. Take a recoverable database backup.
2. Prepare application changes and an idempotent schema upgrade. Update fresh database initialization and the startup migration runner together. The current runner applies explicitly listed schema files; adding a numbered file under `migrations/` alone does not execute it.
3. Stop all ingestion/cleanup workers and drain API readers that use the old table name. This includes separately running connector processes.
4. Rename `clickup_chunks` to `internal_document_chunks`, add nullable provenance, backfill and validate it, then enforce the final constraints.
5. Handle migration state explicitly: old table only means rename; new table only means already renamed; both tables present requires investigation rather than silently choosing or merging them.
6. Update the existing legacy move from `document_chunks` so it targets the new table and supplies provenance. Ensure startup SQL cannot recreate `clickup_chunks` or insert rows without the required column after cutover.
7. Deploy the updated readers and writers, verify counts and representative queries, and resume ingestion.
8. Enable `/docs` after the acceptance checks pass.

Prepare rollback before cutover. With writers stopped, an application rollback needs a coordinated reverse table rename and a compatible column state for old writers; leaving a required column that old inserts omit would break ingestion. Retain the backup for recovery if schema rollback is insufficient.

References: [PostgreSQL table modification](https://www.postgresql.org/docs/17/ddl-alter.html) and the repository's [startup schema runner](../backend/src/db/migrate.py).

## Acceptance criteria

- `/docs` retrieves relevant documents from both connectors in a single ranking.
- `/notion` and `/clickup` remain restricted to their configured collections and pipelines.
- Optional task/page references narrow both search branches consistently.
- Equal `chunk_id` values in different collections remain distinct results.
- Re-ingestion replaces a document atomically without duplicate or stale chunks.
- Cleanup for one connector cannot delete the other's content.
- A fresh database and an upgraded database both use the new table name; repeated startup does not recreate the old table.
- No migration row has unknown or conflicting connector provenance.
- Citation labels survive streaming, persistence, and reopening a conversation.
- `/docs` preserves the configured internal generation/sanitization path and history isolation.
- Evaluation includes Notion-only, ClickUp-only, mixed-source, exact-term, paraphrased, scoped, and unanswerable questions.
- Retrieval quality is measured with labelled relevant documents, using Recall@k and ranking quality such as MRR or nDCG, alongside latency and unsupported-answer rates.

## Suggested delivery order

1. Implement and validate the table rename, provenance, and updated ingestion/cleanup contract.
2. Implement combined retrieval, composite chunk identity, and `/docs` routing.
3. Add citation labels and persistence support.
4. Run migration and retrieval acceptance checks before enabling the command.
5. Add conversational query resolution or a reranker only if required by the product scope or supported by evaluation results.
