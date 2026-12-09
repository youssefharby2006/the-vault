"""Parse one auto-embed chunk report and embed its chunks with Ollama.

chunk.py writes one <key>-chunks.txt; parser.py turns it into chunk dicts. This
embeds each chunk and writes one JSON file for the whole document.

The JSON is written once, at the end, and atomically. A run killed mid-embed
therefore leaves no output at all rather than a truncated file that the next run
would mistake for finished work.

Every vector is checked before it is written. A wrong-width or empty embedding
that reaches PostgreSQL fails as a type error hundreds of rows into a batch,
which says nothing about which chunk or which model caused it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
from pathlib import Path

import requests

from ingestion_pipeline import document as layout
from ingestion_pipeline.document import atomic_write_text
from ingestion_pipeline.parser import parse_chunk_file
from ingestion_pipeline.retry import is_transient_http, with_retries

log = logging.getLogger(__name__)

EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "qwen3-embedding:4b")

# Ollama runs on the host in the container setup, so the host has to come from
# the environment. Hard-coding localhost made every containerised run fail.
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
REQUEST_TIMEOUT_SECONDS = float(
    os.environ.get("OLLAMA_REQUEST_TIMEOUT_SECONDS", "300")
)

# Must match halfvec(2560) in db/chunks.sql. Checked here so a model swap fails
# with a readable message at embed time rather than at insert time.
EXPECTED_DIMENSION = int(os.environ.get("EMBEDDING_DIMENSION", "2560"))

# Retrieval queries every collection, so this labels provenance without
# hiding the chunks from search.
COLLECTION = "external_evidence"

_sessions = threading.local()


class EmbeddingError(RuntimeError):
    """The embedding service answered, but not with a usable vector."""


class EmbeddingStopped(RuntimeError):
    """The caller asked to stop between chunks. Nothing was written.

    Not an EmbeddingError: nothing is wrong with the model or the document,
    and a caller that records failures must be able to tell the two apart.
    """


def _session() -> requests.Session:
    """One connection pool per thread; requests.Session is not thread-safe."""
    session = getattr(_sessions, "session", None)
    if session is None:
        session = requests.Session()
        _sessions.session = session
    return session


def _request_embedding(text: str) -> list[float]:
    response = _session().post(
        f"{OLLAMA_HOST}/api/embeddings",
        json={"model": EMBEDDING_MODEL, "prompt": text},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    try:
        payload = response.json()
    except ValueError as err:
        raise EmbeddingError(f"embedding response was not JSON: {err}") from err

    vector = payload.get("embedding")
    if not isinstance(vector, list) or not vector:
        raise EmbeddingError(
            f"no embedding in response from {EMBEDDING_MODEL} (keys: {sorted(payload)})"
        )

    if len(vector) != EXPECTED_DIMENSION:
        raise EmbeddingError(
            f"{EMBEDDING_MODEL} returned {len(vector)} dimensions, "
            f"expected {EXPECTED_DIMENSION}; the model and db/chunks.sql disagree"
        )

    return vector


def embed_text(text: str) -> list[float]:
    """Embed one string with EMBEDDING_MODEL, repeating transient Ollama failures.

    No model or host argument, deliberately: every chunk is stamped with
    EMBEDDING_MODEL, so a vector from any other model would be stored under the
    wrong label. A dimension or payload problem is not retried: it will fail
    identically on every attempt, and the message already says what to fix.
    """
    return with_retries(
        lambda: _request_embedding(text),
        description="ollama embedding",
        should_retry=is_transient_http,
    )


def embed_chunk_file(
    chunk_path: Path,
    output_dir: Path | None = None,
    collection: str = COLLECTION,
    *,
    title: str | None = None,
    metadata: dict[str, object] | None = None,
    stop: threading.Event | None = None,
) -> Path | None:
    """Embed every chunk in one report and write the document's JSON.

    `title` is the reviewer's title for the source. It goes into chunk metadata
    here, while the chunks are in memory, instead of being patched into the JSON
    afterwards. The old pass reopened and rewrote every file in the output
    directory, which both re-touched documents this request had nothing to do
    with and raced any concurrent writer of those files.

    `metadata` carries connector provenance and sensitivity into every chunk,
    alongside the parser's section metadata, before the JSON is committed.

    `stop`, when set, ends the document between chunks with EmbeddingStopped.
    A document is one embedding call per chunk, which on a busy CPU-bound
    Ollama is minutes for a long page, and a shutdown should not have to wait
    that out. Nothing is written, so whatever was indexed before stays.
    """
    output_dir = output_dir or layout.EMBEDDED_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        chunks = parse_chunk_file(str(chunk_path), collection=collection)
    except (OSError, ValueError) as err:
        log.warning("could not parse %s: %s", chunk_path.name, err)
        return None

    if not chunks:
        log.warning("no chunks parsed from %s", chunk_path.name)
        return None

    log.info("embedding %s (%d chunks)", chunk_path.name, len(chunks))

    for index, chunk in enumerate(chunks, start=1):
        if stop is not None and stop.is_set():
            raise EmbeddingStopped(
                f"stopped at chunk {index}/{len(chunks)} of {chunk_path.name}"
            )
        try:
            chunk["embedding"] = embed_text(chunk["content"])
        except (requests.RequestException, EmbeddingError) as err:
            # Partial output is worse than none: the JSON would look complete
            # to the loader and index a document missing most of its chunks.
            log.error(
                "embedding failed on chunk %d/%d of %s: %s",
                index,
                len(chunks),
                chunk_path.name,
                err,
            )
            return None

        chunk["embedding_model"] = EMBEDDING_MODEL
        if title:
            chunk.setdefault("metadata", {})["title"] = title
        if metadata:
            # The document's own keys, alongside the chunker's. Written here
            # for the same reason `title` is: while the chunks are in memory,
            # not patched into the JSON afterwards.
            #
            # Additive and optional on purpose. The corpus refresh
            # (refresh/sweep.py) and external document ingestion
            # (ingestion_pipeline/service.py) both call this without it, and
            # with `metadata` unset this branch does not run, so their chunks
            # are byte-identical to before.
            #
            # The chunker's keys win a collision: they describe the chunk
            # (`chunk_kind`, `header_depth`), while these describe the document
            # it came from, and a document-level value must never overwrite
            # what is true of this particular chunk.
            existing = chunk.setdefault("metadata", {})
            for key, value in metadata.items():
                existing.setdefault(key, value)

    destination = output_dir / f"{chunk_path.stem.removesuffix('-chunks')}.json"
    atomic_write_text(
        destination, json.dumps(chunks, indent=2, ensure_ascii=False)
    )
    log.info("wrote %s (%d chunks)", destination.name, len(chunks))

    return destination


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chunk_files", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, default=layout.EMBEDDED_DIR)
    parser.add_argument("--collection", default=COLLECTION)
    parser.add_argument("--title", default=None)
    args = parser.parse_args()

    written = [
        path
        for chunk_path in args.chunk_files
        if (
            path := embed_chunk_file(
                chunk_path,
                args.output_dir,
                args.collection,
                title=args.title,
            )
        )
    ]
    print(f"\nDone. Wrote {len(written)} file(s) to {args.output_dir}")


if __name__ == "__main__":
    main()
