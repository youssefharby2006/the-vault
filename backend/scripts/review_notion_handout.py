"""Exercise exported pages through real chunking, local embeddings and PostgreSQL.

Requires an explicitly named empty test database; never uses the app's default.
Run with --help. Output includes aggregate results, without document titles/text.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, replace
import json
import logging
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handout", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--initialize-only", action="store_true")
    parser.add_argument("--test-vectors", action="store_true", help="deterministic vectors for structural checks; no semantic evaluation")
    parser.add_argument("--sample-size", type=int, default=0, help="test a small subset with real embeddings")
    args = parser.parse_args()
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    dsn = os.environ["TEST_DATABASE_URL"]
    if not conninfo_to_dict(dsn).get("dbname", "").startswith("notion_review"):
        raise SystemExit("TEST_DATABASE_URL must name an isolated notion_review* database")
    os.environ["DATABASE_URL"] = dsn
    with psycopg.connect(dsn) as conn:
        if conn.execute("SELECT to_regclass('public.ingested_documents')").fetchone()[0]:
            raise SystemExit("Use a fresh empty test database")
        schema_dir = Path(__file__).resolve().parents[1] / "src" / "db"
        for name in ("chunks.sql", "inventory.sql", "internal_document_chunks.sql", "comments.sql", "attachments.sql"):
            sql = "\n".join(line for line in (schema_dir / name).read_text().splitlines()
                            if not line.startswith("\\"))
            conn.execute(sql)
    if args.initialize_only:
        print("Isolated test schema ready", flush=True)
        return

    from ingestion_pipeline import document as layout, inventory, embed
    from notion import config, sync
    from notion.documents import page_document, page_is_eligible
    from notion.export import ExportClient

    args.output.mkdir(parents=True, exist_ok=True)
    for attr, folder in (("FETCHED_DIR", "markdown"), ("CHUNK_DIR", "chunks"),
                         ("EMBEDDED_DIR", "embeddings"), ("LOCK_DIR", "locks")):
        setattr(layout, attr, args.output / folder)
    # Quiet shared pipeline logs: these currently contain title-derived keys.
    logging.basicConfig(level=logging.CRITICAL)
    client = ExportClient(args.handout)
    pages = client.pages_edited_since(0)
    expected = {p.url: page_document(p, client.render_page(p.id).markdown)
                for p in pages if page_is_eligible(p)[0]}
    expected = {url: doc for url, doc in expected.items() if doc is not None}
    stats = {
        "pages": len(pages), "unreadable": client.unreadable,
        "with_body": sum(bool(client.render_page(p.id).markdown) for p in pages),
        "eligible_documents": len(expected),
        "ineligible": sum(not page_is_eligible(p)[0] for p in pages),
        "sensitivities": dict(Counter(p.sensitivity for p in pages)),
    }
    print(json.dumps(stats), flush=True)
    assert len(pages) >= 450 and len(expected) >= 120 and not client.unreadable
    if args.sample_size:
        candidates = sorted((doc for doc in expected.values() if len(doc.markdown) >= 1000),
                            key=lambda doc: len(doc.markdown))[:args.sample_size]
        selected = {doc.page_id for doc in candidates}
        client._pages = {key: value for key, value in client._pages.items() if key in selected}
        expected = {doc.source_path: doc for doc in candidates}
    if args.test_vectors:
        import hashlib
        def test_vector(text):
            digest = hashlib.sha256(text.encode()).digest()
            return [(digest[i % len(digest)] + 1) / 256 for i in range(2560)]
        embed.embed_text = test_vector
    stats["embedding_mode"] = "deterministic_test_vectors" if args.test_vectors else "qwen3-embedding:4b"
    stats["tested_documents"] = len(expected)
    real_process = sync.process_page
    completed = 0

    def progress(*a, **kw):
        nonlocal completed
        result = real_process(*a, **kw)
        completed += 1
        if completed % 10 == 0:
            print(f"Processed {completed} page visits", flush=True)
        return result

    sync.process_page = progress
    started = time.monotonic()
    first = sync.sync_once(client, since=0, catch_up=False, cursor_name="notion_review_export")
    assert not first.errors and not first.failed, first.summary() + repr(first.errors)
    assert first.inserted == len(expected), first.summary()
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT source_path, metadata FROM internal_document_chunks").fetchall()
        assert {r[0] for r in rows} == set(expected)
        for path, metadata in rows:
            doc = expected[path]
            assert metadata["origin"] == "notion"
            assert metadata["sensitivity"] == doc.sensitivity
            assert metadata["notion_page_id"] == doc.page_id
            assert metadata["notion_last_edited"] == doc.metadata["notion_last_edited"]
        assert conn.execute("SELECT count(*) FROM document_chunks").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM ingested_documents").fetchone()[0] == len(expected)
    second = sync.sync_once(client, since=0, catch_up=False, cursor_name="notion_review_export")
    assert not second.errors and second.unchanged == len(expected)
    assert second.chunks_written == second.inserted == second.replaced == 0

    # Shorten an actual sample with several chunks, then prove a stale read
    # cannot overwrite it. The production store/chunker/embedder/loader run.
    with psycopg.connect(dsn) as conn:
        path, old_count = conn.execute("""SELECT source_path, count(*) FROM internal_document_chunks
            GROUP BY source_path ORDER BY count(*) DESC LIMIT 1""").fetchone()
    original = expected[path]
    revised = replace(original, markdown="# Revised sample\n\nA short replacement for lifecycle verification.",
                      metadata={**original.metadata, "notion_last_edited": original.metadata["notion_last_edited"] + 60000})
    outcome, count = sync.ingest_document(revised)
    assert outcome is sync.Outcome.REPLACED and 0 < count < old_count
    assert sync.ingest_document(original) == (sync.Outcome.UNCHANGED, 0)
    assert inventory.lookup(config.COLLECTION, path).content_hash == revised.content_hash
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM internal_document_chunks WHERE source_path=%s", (path,)).fetchone()[0] == count

    from retrieve.hybrid_retriever import HybridRetriever
    class TestEmbedder:
        def embed_text(self, *, text):
            return json.dumps(test_vector(text))
    retriever = HybridRetriever(table="notion", expand_queries=False, collection=config.COLLECTION,
                               embedder=TestEmbedder() if args.test_vectors else None)
    try:
        passages = retriever.retrieve("short replacement lifecycle verification", top_k=8, source_prefix=path)
        assert passages and all(p.source == path for p in passages)
    finally:
        retriever.close()

    def report(value):
        return {k: v for k, v in asdict(value).items() if k not in ("pages_visited", "errors", "file_skips")}

    result = {**stats, "first_pass": report(first), "second_pass": report(second),
              "initial_chunks": len(rows), "replacement_chunks_before": old_count,
              "replacement_chunks_after": count, "scoped_retrieval_passages": len(passages),
              "stale_write_blocked": True, "corpus_rows": 0,
              "seconds": round(time.monotonic() - started, 1)}
    (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
