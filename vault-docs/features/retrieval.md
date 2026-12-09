# Retrieval

Tier 1. Built, with no reranker. Hybrid search over Postgres: pgvector cosine
similarity and Postgres full-text, fused with weighted reciprocal rank fusion.

Code: `backend/src/retrieve/hybrid_retriever.py`,
`backend/src/tools/vault_search.py`, `backend/src/embed/`.

## One retriever per corpus

`VaultSearch` holds a `HybridRetriever` per source and picks one by the
`source` string the API set. A missing retriever returns nothing rather than
answering from the wrong corpus, and logs a warning.

| Source | Table | Collection filter | Expansion | Semantic floor |
|---|---|---|---|---|
| `documents` | `document_chunks` | none | on | on (0.52) |
| `comments` | `task_comments` | none, both connectors | off | off |
| `clickup` | `internal_document_chunks` | `clickup_internal` | off | off |
| `notion` | `internal_document_chunks` | `notion_internal` | off | off |
| `docs` | `internal_document_chunks` | both, by `source_pipeline` | off | off |

Table names are chosen from a fixed dictionary, never taken from a caller,
because a table name cannot be a bound parameter in SQL.

## The pipeline

1. **Embed the query.** `QwenOllamaEmbedder` calls Ollama with
   `qwen3-embedding:4b` and the Qwen instruct prefix, producing a 2560
   dimension vector. A failure raises and fails the question.
2. **Expand the query, corpus only.** One Claude call adds keywords for the
   keyword half. Any failure or empty result searches the question as typed:
   expansion is an optimisation, never a dependency.
3. **Dense search.** `1 - (embedding <=> query)` over an HNSW cosine index,
   `candidate_pool` rows (default 30).
4. **Keyword search.** `websearch_to_tsquery` with `ts_rank_cd` over a
   generated `tsvector` with a GIN index, the same number of rows. This is
   cover density, not BM25; BM25 would need an extension nobody installed.
5. **Fuse.** Weighted reciprocal rank fusion, `dense_weight` 0.8 and
   `sparse_weight` 0.2, `rrf_k` 60. These are constructor defaults, not
   measured optima.
6. **Floor, corpus only.** Anything below `RETRIEVAL_MIN_SEMANTIC_SCORE`
   (0.52) on the raw cosine score is dropped.
7. **Spread across documents.** At most `max_per_document` (2) passages from
   one document, unless the caller named a source. Deferred passages come back
   if nothing else fills the room, so the caller always gets `top_k` when
   `top_k` candidates exist.

Each stage writes its own timing line, because an embedding call, a Claude
subprocess and two Postgres queries are four different kinds of problem and one
retrieval duration cannot tell them apart. The query text is never logged.

## Two scores, for two jobs

`RetrievedChunk` carries both:

- `score` is the fused RRF value. It is arithmetic on ranks, so the top three
  of every query come back around 0.0131, 0.0129, 0.0127 whether the passage
  answers the question or not. Nothing can threshold on it.
- `semantic_score` is the raw cosine similarity, which does vary with how close
  the passage is. That is what the floor uses. It is zero when a chunk was
  found by the keyword half alone.

The floor was calibrated on 2026-09-09 against `hubspot_docs`: 160 questions
the corpus demonstrably answers scored 0.555 at the lowest, and 12 it cannot
answer at all scored 0.433 at the highest. It was raised from 0.50 to 0.52 on
2026-09-14 after the gold-set run. Over 150 identical questions it cost
nothing: hit@1, hit@5, hit@10, MRR and nDCG were unmoved.

It is off for the command corpora, which are different text and have not been
calibrated, and off whenever the caller named a source, because `/attachment`
and `/clickup` narrow to one document deliberately.

**The floor is not the routing signal.** FR-9 routing is the Claude evaluator
in `orchestration/nodes/evaluate_internal.py`. The floor exists so a passage
the corpus cannot support never reaches the writer.

## Narrowing to one task or page

`source_prefix_for` in `tools/vault_search.py` turns a task or page id into the
prefix its documents share: `https://app.clickup.com/t/<id>` for ClickUp,
`https://www.notion.so/<id>` for Notion, decided by shape (a Notion page id is
32 hex digits). Both searches then filter on `source_path = prefix` or
`source_path LIKE prefix?%`, which is how a task description and its
attachments are addressed.

## Citation titles

`_title_of` decides what a chunk's document is called in a citation. The
chunker writes the document title into chunk metadata, so a ClickUp attachment
carries its own file name. The fallback is the storage name rather than the
path, because the path is a URL with a UUID in it. For the scraped corpus,
which mostly has no metadata title, the first heading is used.

## Measured

See [retrieval-evaluation.md](retrieval-evaluation.md) and
`docs/retrieval-baseline-2026-09-14.md`. On the development split: fusion
scores recall@10 0.917 and nDCG@10 0.806. Dense, keyword and fusion score
almost alike on that set because a model writing questions from an article
shares its vocabulary, which flatters the keyword half. The numbers are a
floor, not a claim about real traffic.

Query expansion changed no question's outcome on that set (MRR 0.773 against
0.768) and costs a median 9.2 seconds of retrieval time against 12 milliseconds
without it. It stays on by ruling of 2026-09-14, cost accepted.

## Watch out

- **The connection must stay `autocommit=True`.** It is the one long-lived
  connection in the process and it only ever SELECTs. Under psycopg defaults
  the first query opened a transaction that never ended, holding a snapshot
  Postgres could not vacuum past and leaving every later retrieval answering
  "current transaction is aborted" after one failed statement. Covered by
  `tests/test_hybrid_retriever.py::TestTheConnectionDoesNotHoldATransaction`.
- **There is no `Retriever` protocol.** Callers type-hint the concrete class.
  NFR-4 wants an interface here.
- **The semantic floor removes keyword-only hits on the corpus**, so the
  keyword half can only re-rank dense hits there. Changing that means redoing
  the calibration.
- **Fusion weights and the candidate pool are defaults, not results.**
