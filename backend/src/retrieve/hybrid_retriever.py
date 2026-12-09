from __future__ import annotations

import json
import logging

import os
import time
from collections.abc import Callable
from typing import Any

import psycopg
import psycopg.rows
import subprocess

from config import CLAUDE_COMMAND
from retrieve.model import RetrievedChunk
from embed.qwen_embedder import QwenOllamaEmbedder
from config import EMBEDDING_MODEL, GENERATION_MODEL
from timing import elapsed_ms, log_timing

log = logging.getLogger(__name__)

# The cosine similarity below which a passage is the nearest thing in the
# corpus rather than an answer to the question.
#
# Calibrated 2026-09-09 against hubspot_docs: 160 questions the corpus
# demonstrably answers, 150 article headlines and 10 written the way a
# consultant would ask them, scored 0.555 at the lowest; 12 it cannot answer at
# all, from the capital of France to how to bake sourdough, scored 0.433 at the
# highest. 0.5 sat in the middle of that gap with the same margin either way.
#
# Raised to 0.52 on 2026-09-14 after the gold-set measurement
# (docs/retrieval-baseline-2026-09-14.md): at 0.50 every answerable dev
# question survived but only 12 of 31 unanswerable ones were refused, and
# 0.55 already cost one answerable question in a hundred. 0.52 still keeps
# every answerable one and refuses 14 of the 31.
#
# It exists because the fused score cannot do this job. Reciprocal rank fusion
# is arithmetic on positions, so the top three of every query come back around
# 0.0131, 0.0129, 0.0127 whether the passage answers the question or not.
# Without this the writer was handed HubL postal-code documentation for "what
# is the capital of France" with nothing to say that was wrong.
#
# Lives here rather than in config.py, which is main's file and is copied
# rather than edited on this branch.
MIN_SEMANTIC_SCORE = float(
    os.environ.get("RETRIEVAL_MIN_SEMANTIC_SCORE", "0.52") or 0
)

# The tables this retriever can read. Named here rather than accepted as a
# string, because these go into SQL by interpolation and a table name cannot be
# a bound parameter. A caller picks a key; nothing reaches the query text that
# is not on this list.
#
# Internal documents stay separate from the general corpus. `/docs` searches
# both connector collections; `/clickup` and `/notion` narrow the same table.
# All three use the configured internal-document writer and no query expansion.
TABLES = {
    "documents": "document_chunks",
    "comments": "task_comments",
    "clickup": "internal_document_chunks",
    "notion": "internal_document_chunks",
    "docs": "internal_document_chunks",
}

DEFAULT_TABLE = "documents"

# Narrowing to one source's documents: everything a ClickUp task produced
# shares the task URL as the prefix of its source_path (the description is the
# URL itself, an attachment adds `?attachment=<id>`).
SOURCE_FILTER = "(source_path = %(prefix)s OR source_path LIKE %(prefix_like)s)"

# Narrowing to one connector's rows inside a shared table: internal_document_chunks
# holds ClickUp's task documents under one collection and Notion's pages
# under another, and task_comments holds both connectors' discussions.
COLLECTION_FILTER = "collection = %(collection)s"
PIPELINE_FILTER = """(
    (source_pipeline = 'clickup' AND collection = %(clickup_collection)s)
    OR (source_pipeline = 'notion' AND collection = %(notion_collection)s)
)"""


def _clauses(*, filtered: bool, by_collection: bool, by_pipeline: bool = False) -> list[str]:
    clauses = []
    if by_collection:
        clauses.append(COLLECTION_FILTER)
    if by_pipeline:
        clauses.append(PIPELINE_FILTER)
    if filtered:
        clauses.append(SOURCE_FILTER)
    return clauses


def _semantic_sql(
    table: str, *, filtered: bool = False, by_collection: bool = False,
    by_pipeline: bool = False,
) -> str:
    clauses = _clauses(filtered=filtered, by_collection=by_collection, by_pipeline=by_pipeline)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    pipeline = "source_pipeline" if table == TABLES["docs"] else "NULL::text AS source_pipeline"
    return f"""
SELECT chunk_id, collection, source_path, source_name, header_path, header_text,
       content, metadata, chunk_index, {pipeline},
       1 - (embedding <=> %(query_embedding)s::halfvec) AS semantic_score
  FROM {table}{where}
 ORDER BY embedding <=> %(query_embedding)s::halfvec
 LIMIT %(limit)s
"""


def _keyword_sql(
    table: str, *, filtered: bool = False, by_collection: bool = False,
    by_pipeline: bool = False,
) -> str:
    extra = "".join(
        f"\n   AND {clause}"
        for clause in _clauses(filtered=filtered, by_collection=by_collection, by_pipeline=by_pipeline)
    )
    pipeline = "source_pipeline" if table == TABLES["docs"] else "NULL::text AS source_pipeline"
    return f"""
SELECT chunk_id, collection, source_path, source_name, header_path, header_text,
       content, metadata, chunk_index, {pipeline},
       ts_rank_cd(search_vector, websearch_to_tsquery('english', %(query)s)) AS keyword_score
  FROM {table}
 WHERE search_vector @@ websearch_to_tsquery('english', %(query)s){extra}
 ORDER BY keyword_score DESC
 LIMIT %(limit)s
"""


def _title_of(row: dict) -> str:
    """What to call this chunk's document in a citation.

    The chunker writes the document's title into the chunk metadata, so a
    ClickUp attachment carries its own filename there. Falling back to the
    storage name rather than the path, because the path is a URL with a UUID
    in it and reads as noise beside an answer.

    The scraped corpus mostly has no metadata title, and its storage name is a
    slug (`crm_properties_create-and-edit-properties`). The first heading on
    the path is the page's own H1, which is the name a reader knows it by.
    """
    metadata = row.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            metadata = None
    if isinstance(metadata, dict):
        title = str(metadata.get("title") or "").strip()
        if title:
            return title
    header_path = row.get("header_path")
    if isinstance(header_path, (list, tuple)) and header_path:
        heading = str(header_path[0] or "").strip()
        if heading:
            return heading
    return str(row.get("source_name") or row.get("source_path") or "")


# Characters Postgres refuses in a text field. A question arrives as JSON, and
# JSON permits \u0000, so a client can send one without trying: it survives
# `.strip()` in the route, reaches the keyword search, and psycopg raises
# DataError there. Stripped rather than rejected, because the rest of the
# question is still a perfectly good thing to search for.
_UNSEARCHABLE = str.maketrans("", "", "\x00")


def _searchable(query: str) -> str:
    """The query as Postgres and the embedder will accept it."""
    return (query or "").translate(_UNSEARCHABLE)


def _like_prefix(prefix: str) -> str:
    """`prefix?%`, with LIKE's own wildcards in the prefix escaped."""
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}?%"


SEMANTIC_SQL = _semantic_sql(TABLES[DEFAULT_TABLE])
KEYWORD_SQL = _keyword_sql(TABLES[DEFAULT_TABLE])


class HybridRetriever:
    def __init__(
        self,
        embedder: QwenOllamaEmbedder | None = None,
        dsn: str | None = None,
        embedding_model: str = EMBEDDING_MODEL,
        expansion_model: str = GENERATION_MODEL,
        ollama_host: str | None = None,
        candidate_pool: int = 30,
        dense_weight: float = 0.8,
        sparse_weight: float = 0.2,
        rrf_k: int = 60,
        timeout: float = 120.0,
        table: str = DEFAULT_TABLE,
        expand_queries: bool = True,
        max_per_document: int = 2,
        min_semantic_score: float = 0.0,
        collection: str | None = None,
        source_collections: dict[str, str] | None = None,
        expander: Callable[[str], str] | None = None,
    ) -> None:
        if table not in TABLES:
            raise ValueError(
                f"unknown table {table!r}; expected one of {sorted(TABLES)}"
            )
        self.table = table
        # One collection inside the table, or the whole table when None. The
        # ClickUp and Notion connectors share internal_document_chunks, so `/clickup`
        # and `/notion` each read their own collection; `/comments` reads the
        # whole of task_comments, both connectors' discussions.
        self.collection = collection or None
        self.source_collections = dict(source_collections or {})
        if table in {"clickup", "notion"} and self.collection:
            self.source_collections = {table: self.collection}
        if table == "docs" and not self.source_collections:
            raise ValueError("docs retrieval requires explicit source_collections")
        if self.source_collections:
            if TABLES[table] != TABLES["docs"]:
                raise ValueError("source_collections is only supported for internal documents")
            if not self.source_collections.keys() <= {"clickup", "notion"}:
                raise ValueError("unknown source pipeline")
            collections = list(self.source_collections.values())
            if not all(collections) or len(set(collections)) != len(collections):
                raise ValueError("source pipelines require distinct, non-empty collections")
        by_collection = self.collection is not None
        by_pipeline = bool(self.source_collections)
        self._semantic_sql = _semantic_sql(
            TABLES[table], by_collection=by_collection, by_pipeline=by_pipeline,
        )
        self._keyword_sql = _keyword_sql(
            TABLES[table], by_collection=by_collection, by_pipeline=by_pipeline,
        )
        self._semantic_sql_filtered = _semantic_sql(
            TABLES[table], filtered=True, by_collection=by_collection, by_pipeline=by_pipeline
        )
        self._keyword_sql_filtered = _keyword_sql(
            TABLES[table], filtered=True, by_collection=by_collection, by_pipeline=by_pipeline
        )
        # Keyword expansion sends the question to a model. Off for the tables
        # whose questions must never leave the machine.
        self.expand_queries = expand_queries
        # How the expansion prompt is answered: a prompt in, keywords out. The
        # API passes the shared Claude-then-backup client here; without one
        # (the bench, the demo scripts) the CLI is started directly.
        self.expander = expander
        self.dsn = dsn or os.environ.get(
            "DATABASE_URL",
            "postgresql://vault:vault_secret@localhost:5432/vault_db",
        )
        self.embedding_model = embedding_model
        self.expansion_model = expansion_model
        self.ollama_host = (
            ollama_host
            or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        ).rstrip("/")
        self.embedder = embedder or QwenOllamaEmbedder(
            model=self.embedding_model,
            host=self.ollama_host,
        )
        self.candidate_pool = candidate_pool
        self.max_per_document = max_per_document
        # Below this, a passage is the nearest thing in the corpus rather than
        # an answer, and passing it to the writer invites a confident reply
        # built on nothing. Zero is off, which is the default because the value
        # has only been calibrated for one collection. See MIN_SEMANTIC_SCORE.
        self.min_semantic_score = min_semantic_score
        self.dense_weight = dense_weight
        self.sparse_weight = sparse_weight
        self.rrf_k = rrf_k
        self.timeout = timeout

        # `autocommit=True`, on a connection that only ever SELECTs.
        #
        # psycopg defaults to False, so the first query opened a transaction
        # that nothing ever ended: this connection lives for the life of the
        # process and there is no commit or rollback anywhere in this file. Two
        # consequences, both measured against a real server:
        #
        #   * The connection sat `idle in transaction` forever, holding a
        #     snapshot Postgres cannot vacuum past. The weekend sweep rewrites
        #     document_chunks wholesale, so the dead rows accumulate.
        #   * One failed statement put the transaction in the aborted state,
        #     and every retrieval afterwards answered "current transaction is
        #     aborted, commands ignored until end of transaction block". There
        #     is no rollback on this path, so retrieval stayed broken for the
        #     whole deployment until somebody restarted the process.
        #
        # Nothing is given up. Every statement here is a read, and under READ
        # COMMITTED each one already took its own snapshot; autocommit only
        # stops the transaction outliving the statement that needed it.
        self._conn = psycopg.connect(self.dsn, autocommit=True)

    def close(self) -> None:
        self._conn.close()

    def _embed_query(self, query: str) -> str:
        if self.embedding_model.startswith("nomic-embed-text"):
            formatted = f"search_query: {query}"
        else:
            formatted = (
                "Instruct: Given a search query, retrieve relevant "
                "passages that answer the query\n"
                f"Query: {query}"
            )
        return self.embedder.embed_text(text=formatted)

    def _filter_params(self, source_prefix: str | None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if self.source_collections:
            params["clickup_collection"] = self.source_collections.get("clickup")
            params["notion_collection"] = self.source_collections.get("notion")
        if self.collection is not None:
            params["collection"] = self.collection
        if source_prefix:
            params["prefix"] = source_prefix
            params["prefix_like"] = _like_prefix(source_prefix)
        return params

    def _semantic_search(
        self,
        query_embedding: str,
        limit: int = 30,
        source_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = self._semantic_sql_filtered if source_prefix else self._semantic_sql
        with self._conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                sql,
                {
                    "query_embedding": query_embedding,
                    "limit": limit,
                    **self._filter_params(source_prefix),
                },
            )
            return cur.fetchall()

    def _keyword_search(
        self,
        query: str,
        limit: int = 30,
        source_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = self._keyword_sql_filtered if source_prefix else self._keyword_sql
        with self._conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(
                sql,
                {
                    "query": query,
                    "limit": limit,
                    **self._filter_params(source_prefix),
                },
            )
            return cur.fetchall()

    def _expand_query(self, query: str) -> str:
        prompt = (
            "Rewrite the following question into a short list of "
            "search keywords and synonyms that would appear in "
            "HubSpot documentation or code. Include technical terms, "
            "function names, HTML attributes, and JavaScript event names "
            "where relevant. Return ONLY the keywords, space-separated, "
            "no explanation.\n\n"
            f"Question: {query}"
        )

        if self.expander is not None:
            return self._expand_through(self.expander, prompt, query)

        # Without an expander this spawns a Claude process directly rather
        # than through ClaudeProcessManager, so it is not counted against
        # CLAUDE_MAX_CONCURRENCY, cannot report a queue wait and has no backup.
        # It is reported here with queued=false so that the bypass is visible
        # in the same place as every other Claude call.
        started = time.perf_counter()

        def report(status: str, error: str | None = None) -> None:
            log_timing(
                "claude_call",
                purpose="query_expansion",
                queued=False,
                queue_wait_ms=0,
                execution_ms=elapsed_ms(started),
                total_ms=elapsed_ms(started),
                status=status,
                **({"error": error} if error else {}),
            )

        try:
            result = subprocess.run(
                [CLAUDE_COMMAND, "-p", prompt],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )

            if result.returncode != 0:
                report("failed", f"exit_{result.returncode}")
                log.warning(
                    "query expansion failed (exit %d), searching the question "
                    "as typed: %s",
                    result.returncode,
                    (result.stderr or "").strip()[:200],
                )
                return query

            expanded = result.stdout.strip()

            if not expanded:
                report("empty")
                log.warning("query expansion returned nothing, searching the "
                            "question as typed")
                return query

            report("ok")
            return f"{query} {expanded}"

        except FileNotFoundError as exc:
            report("error", type(exc).__name__)
            # The one that matters. Expansion is what carries the keyword half
            # across a paraphrase, and without it that half finds under half of
            # what it should. Silently returning the question meant a missing
            # CLI degraded retrieval indefinitely with nothing to see.
            log.warning(
                "query expansion is unavailable: %s is not on PATH. The keyword "
                "search will use the question as typed, which finds noticeably "
                "less when the wording differs from the documentation's.",
                CLAUDE_COMMAND,
            )
            return query
        except subprocess.TimeoutExpired as exc:
            report("timeout", type(exc).__name__)
            log.warning("query expansion timed out after %ss, searching the "
                        "question as typed", self.timeout)
            return query
        except Exception as exc:
            # Swallowed on purpose: expansion is an optimisation and the plain
            # query still works. Reported, because a 120-second timeout here
            # otherwise looks exactly like slow retrieval.
            report("error", type(exc).__name__)
            log.warning("query expansion raised, searching the question as "
                        "typed", exc_info=True)
            return query

    @staticmethod
    def _expand_through(
        expander: Callable[[str], str], prompt: str, query: str
    ) -> str:
        """Expansion through the backend's shared model client.

        The client logs its own call, paces it and falls back like every other
        model call, so nothing is timed here. A failure is swallowed for the
        same reason as below: expansion is an optimisation, and the question
        as typed still searches.
        """
        try:
            expanded = (expander(prompt) or "").strip()
        except Exception:
            log.warning("query expansion failed, searching the question as "
                        "typed", exc_info=True)
            return query

        if not expanded:
            log.warning("query expansion returned nothing, searching the "
                        "question as typed")
            return query
        return f"{query} {expanded}"

    def _reciprocal_rank_fusion(
        self,
        semantic_results: list[dict[str, Any]],
        keyword_results: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        scored: dict[tuple[str, str], tuple[float, float, float, dict[str, Any]]] = {}

        for rank, row in enumerate(semantic_results):
            cid = (row["collection"], row["chunk_id"])
            rrf = self.dense_weight / (self.rrf_k + rank + 1)
            scored[cid] = (rrf, row.get("semantic_score", 0.0), 0.0, row)

        for rank, row in enumerate(keyword_results):
            cid = (row["collection"], row["chunk_id"])
            rrf = self.sparse_weight / (self.rrf_k + rank + 1)
            if cid in scored:
                prev_rrf, sem, _, prev_row = scored[cid]
                scored[cid] = (prev_rrf + rrf, sem, row.get("keyword_score", 0.0), prev_row)
            else:
                scored[cid] = (rrf, 0.0, row.get("keyword_score", 0.0), row)

        fused = sorted(scored.values(), key=lambda x: x[0], reverse=True)

        results = []
        for fusion_score, semantic_score, keyword_score, row in fused[: self.candidate_pool]:
            row["fusion_score"] = fusion_score
            row["semantic_score"] = semantic_score
            row["keyword_score"] = keyword_score
            results.append(row)
        return results

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        *,
        source_prefix: str | None = None,
    ) -> list[RetrievedChunk]:
        """The best chunks for `query`, optionally only those under one source.

        `source_prefix` narrows both searches to rows whose source_path is the
        prefix itself or the prefix followed by `?`, which is how one task's
        description and attachments are addressed.
        """
        # Four stages with four different failure modes: an embedding call to
        # Ollama, a Claude subprocess, and two Postgres queries. Reported
        # separately because they are separate machines' worth of problem, and
        # a single retrieval duration cannot tell them apart. The query text is
        # never written: on the answer path it is the consultant's question.
        started = time.perf_counter()

        query = _searchable(query)

        # Negative slicing, otherwise: `fused[:-5]` is everything but the last
        # five, so a caller passing a negative top_k got a long list of results
        # rather than none or an error.
        top_k = max(0, top_k)

        mark = time.perf_counter()
        query_embedding = self._embed_query(query)
        embed_ms = elapsed_ms(mark)

        mark = time.perf_counter()
        expanded_query = self._expand_query(query) if self.expand_queries else query
        expand_ms = elapsed_ms(mark)

        # candidate_pool, not a hard-coded 30. It only trimmed the fused list
        # before, so widening it to chase recall changed nothing: both searches
        # still asked for thirty rows and the extra capacity had nothing to
        # hold. A knob that does not move anything is worse than no knob.
        mark = time.perf_counter()
        semantic_results = self._semantic_search(
            query_embedding, limit=self.candidate_pool, source_prefix=source_prefix
        )
        semantic_ms = elapsed_ms(mark)

        mark = time.perf_counter()
        keyword_results = self._keyword_search(
            expanded_query, limit=self.candidate_pool, source_prefix=source_prefix
        )
        keyword_ms = elapsed_ms(mark)

        mark = time.perf_counter()
        fused = self._reciprocal_rank_fusion(semantic_results, keyword_results)
        fuse_ms = elapsed_ms(mark)

        # Never more than the candidate pool, whatever top_k says: the two
        # searches ask for 30 rows each and the fusion keeps candidate_pool of
        # them, so asking for a thousand returns what there is.
        if self.min_semantic_score > 0 and source_prefix is None:
            # Not when the caller named a source. `/attachment` and `/clickup`
            # narrow to one document deliberately, and "summarise this task" is
            # a fair question whose passages need not resemble it at all.
            fused = [
                row
                for row in fused
                if row.get("semantic_score", 0.0) >= self.min_semantic_score
            ]

        top = self._spread_across_documents(
            fused, top_k, unlimited=source_prefix is not None
        )

        log_timing(
            "retrieval",
            query_chars=len(query),
            embed_ms=embed_ms,
            expand_ms=expand_ms,
            expanded=expanded_query != query,
            semantic_ms=semantic_ms,
            keyword_ms=keyword_ms,
            fuse_ms=fuse_ms,
            semantic_hits=len(semantic_results),
            keyword_hits=len(keyword_results),
            candidates=len(fused),
            returned=len(top),
            top_k=top_k,
            total_ms=elapsed_ms(started),
            status="ok",
        )

        retrieved: list[RetrievedChunk] = []
        for row in top:
            retrieved.append(
                RetrievedChunk(
                    id=row["chunk_id"],
                    text=row["content"],
                    source=row["source_path"] or row["source_name"],
                    score=row["fusion_score"],
                    title=_title_of(row),
                    semantic_score=row.get("semantic_score", 0.0),
                    keyword_score=row.get("keyword_score", 0.0),
                    collection=row["collection"],
                    source_pipeline=row.get("source_pipeline"),
                )
            )

        return retrieved

    def _spread_across_documents(
        self, fused: list[dict[str, Any]], top_k: int, *, unlimited: bool
    ) -> list[dict[str, Any]]:
        """`top_k` results from as many documents as the ranking allows.

        Two of the three passages returned for "how do we stop duplicate
        contacts being created" were the same article, and the same for
        "stop emailing people who unsubscribed". An answer's context budget is
        the scarce thing here, and spending it on one article twice buys
        nothing when the next article down is also relevant. Ordering is
        untouched: this only defers a document's third passage until every
        other candidate has been offered, and takes it back if nothing else
        fills the room.

        Not applied when the caller named a source. `/attachment` and
        `/clickup` narrow to one document on purpose, and every passage they
        get is from it by definition.
        """
        if unlimited or self.max_per_document <= 0:
            return fused[:top_k]

        kept: list[dict[str, Any]] = []
        deferred: list[dict[str, Any]] = []
        seen: dict[tuple[str, str], int] = {}

        for row in fused:
            if len(kept) >= top_k:
                break
            source = (row["collection"], row["source_path"] or row["source_name"])
            if seen.get(source, 0) >= self.max_per_document:
                deferred.append(row)
                continue
            seen[source] = seen.get(source, 0) + 1
            kept.append(row)

        # Rather than return fewer results than asked for.
        for row in deferred:
            if len(kept) >= top_k:
                break
            kept.append(row)

        return kept
