"""Re-index stored document chunks with the configured local embedding model."""

from __future__ import annotations

import os

import httpx
import psycopg

from config import EMBEDDING_MODEL, EMBEDDING_STORAGE_DIMENSION


DEFAULT_DSN = "postgresql://vault:vault_secret@localhost:5432/vault_db"
BATCH_SIZE = 32


def _vector_literal(values: list[float]) -> str:
    if len(values) > EMBEDDING_STORAGE_DIMENSION:
        raise RuntimeError(
            f"Embedding has {len(values)} dimensions, which exceeds the "
            f"{EMBEDDING_STORAGE_DIMENSION}-dimension database column."
        )

    padded = [*values]
    padded.extend([0.0] * (EMBEDDING_STORAGE_DIMENSION - len(padded)))
    return "[" + ",".join(str(float(value)) for value in padded) + "]"


def reindex() -> None:
    dsn = os.environ.get("DATABASE_URL", DEFAULT_DSN)
    ollama_host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")

    with psycopg.connect(dsn) as connection:
        rows = connection.execute(
            """
            SELECT collection, chunk_id, content
              FROM document_chunks
             WHERE embedding_model <> %s
             ORDER BY collection, chunk_id
            """,
            (EMBEDDING_MODEL,),
        ).fetchall()

        if not rows:
            print(f"All document chunks already use {EMBEDDING_MODEL}.")
            return

        print(f"Re-indexing {len(rows)} chunks with {EMBEDDING_MODEL}...")

        with httpx.Client(timeout=300.0) as client:
            for offset in range(0, len(rows), BATCH_SIZE):
                batch = rows[offset : offset + BATCH_SIZE]
                response = client.post(
                    f"{ollama_host}/api/embed",
                    json={
                        "model": EMBEDDING_MODEL,
                        "input": [
                            f"search_document: {content}"
                            for _collection, _chunk_id, content in batch
                        ],
                    },
                )
                response.raise_for_status()
                embeddings = response.json().get("embeddings")

                if not isinstance(embeddings, list) or len(embeddings) != len(batch):
                    raise RuntimeError("Ollama returned an invalid embedding batch.")

                updates = []
                for (collection, chunk_id, _content), embedding in zip(
                    batch,
                    embeddings,
                    strict=True,
                ):
                    if not isinstance(embedding, list):
                        raise RuntimeError("Ollama returned an invalid embedding vector.")
                    updates.append(
                        (
                            EMBEDDING_MODEL,
                            _vector_literal(embedding),
                            collection,
                            chunk_id,
                        )
                    )

                with connection.cursor() as cursor:
                    cursor.executemany(
                        """
                        UPDATE document_chunks
                           SET embedding_model = %s,
                               embedding = %s::halfvec
                         WHERE collection = %s
                           AND chunk_id = %s
                        """,
                        updates,
                    )
                print(f"Indexed {min(offset + len(batch), len(rows))}/{len(rows)}")

        connection.commit()
        print("Embedding re-index complete.")


if __name__ == "__main__":
    reindex()
