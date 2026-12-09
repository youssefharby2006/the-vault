"""Bulk-load JSON embedding files into the document_chunks table.

Usage:
    python -m src.db.load_embeddings [--dir path/to/json_embeddings]

Requires:
    - PostgreSQL running with pgvector and the chunks.sql schema applied
    - DATABASE_URL env var (defaults to docker-compose local dev value)
"""

from __future__ import annotations

import glob
import json
import os
import sys
import time

import psycopg

DEFAULT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "json_embeddings")
DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"

UPSERT_SQL = """
INSERT INTO document_chunks (
    collection, chunk_id, manifest_path, source_path, source_name,
    chunk_index, token_count, header_path, header_text, content,
    metadata, embedding_model, embedding
)
VALUES (
    %(collection)s, %(chunk_id)s, %(manifest_path)s, %(source_path)s,
    %(source_name)s, %(chunk_index)s, %(token_count)s, %(header_path)s,
    %(header_text)s, %(content)s, %(metadata)s, %(embedding_model)s,
    %(embedding)s::halfvec
)
ON CONFLICT (collection, chunk_id) DO UPDATE SET
    manifest_path   = EXCLUDED.manifest_path,
    source_path     = EXCLUDED.source_path,
    source_name     = EXCLUDED.source_name,
    chunk_index     = EXCLUDED.chunk_index,
    token_count     = EXCLUDED.token_count,
    header_path     = EXCLUDED.header_path,
    header_text     = EXCLUDED.header_text,
    content         = EXCLUDED.content,
    metadata        = EXCLUDED.metadata,
    embedding_model = EXCLUDED.embedding_model,
    embedding       = EXCLUDED.embedding::halfvec
"""

BATCH_SIZE = 200


def embedding_to_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vec) + "]"


def load_file(path: str) -> list[dict]:
    with open(path) as f:
        chunks = json.load(f)

    rows = []
    for chunk in chunks:
        rows.append(
            {
                "collection": chunk["collection"],
                "chunk_id": chunk["chunk_id"],
                "manifest_path": chunk["manifest_path"],
                "source_path": chunk["source_path"],
                "source_name": chunk["source_name"],
                "chunk_index": chunk["chunk_index"],
                "token_count": chunk["token_count"],
                "header_path": chunk["header_path"],
                "header_text": chunk["header_text"],
                "content": chunk["content"],
                "metadata": json.dumps(chunk.get("metadata", {})),
                "embedding_model": chunk["embedding_model"],
                "embedding": embedding_to_pgvector(chunk["embedding"]),
            }
        )
    return rows


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Load JSON embeddings into PostgreSQL")
    parser.add_argument("--dir", default=DEFAULT_DIR, help="Directory with JSON files")
    parser.add_argument("--dsn", default=None, help="PostgreSQL connection string")
    args = parser.parse_args()

    dsn = args.dsn or os.environ.get("DATABASE_URL", DEFAULT_DSN)
    json_dir = os.path.abspath(args.dir)
    files = sorted(glob.glob(os.path.join(json_dir, "*.json")))

    if not files:
        print(f"No JSON files found in {json_dir}")
        sys.exit(1)

    print(f"Found {len(files)} JSON files in {json_dir}")
    print(f"Connecting to {dsn.split('@')[-1]}...")

    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
        print("pgvector extension confirmed.")

        total_inserted = 0
        t0 = time.monotonic()

        with conn.cursor() as cur:
            batch: list[dict] = []

            for i, filepath in enumerate(files, 1):
                rows = load_file(filepath)
                batch.extend(rows)

                if len(batch) >= BATCH_SIZE:
                    cur.executemany(UPSERT_SQL, batch)
                    total_inserted += len(batch)
                    batch.clear()
                    conn.commit()

                if i % 100 == 0:
                    elapsed = time.monotonic() - t0
                    print(f"  {i}/{len(files)} files | {total_inserted} chunks | {elapsed:.1f}s")

            if batch:
                cur.executemany(UPSERT_SQL, batch)
                total_inserted += len(batch)
                conn.commit()

        elapsed = time.monotonic() - t0
        print(f"Done: {total_inserted} chunks from {len(files)} files in {elapsed:.1f}s")


if __name__ == "__main__":
    main()
