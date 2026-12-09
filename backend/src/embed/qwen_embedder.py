import os
import time

import httpx

from config import EMBEDDING_MODEL, EMBEDDING_STORAGE_DIMENSION
from timing import elapsed_ms, log_timing


class QwenOllamaEmbedder:
    def __init__(
        self,
        model: str = EMBEDDING_MODEL,
        host: str | None = None,
        timeout: float = 120.0,
        storage_dimension: int = EMBEDDING_STORAGE_DIMENSION,
    ) -> None:
        self.model = model
        self.host = (
            host or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        ).rstrip("/")
        self.timeout = timeout
        self.storage_dimension = storage_dimension

    def embed_text(self, text: str) -> str:
        # Every retrieval pays for one of these, and every ingested chunk pays
        # for another, so it is worth knowing whether the embedding model is
        # resident or being loaded on each call. The text is measured, not
        # written: it is either a consultant's question or corpus content.
        started = time.perf_counter()

        try:
            response = httpx.post(
                f"{self.host}/api/embeddings",
                json={"model": self.model, "prompt": text},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            log_timing(
                "embedding",
                model=self.model,
                chars=len(text),
                total_ms=elapsed_ms(started),
                status="error",
                error=type(exc).__name__,
            )
            raise RuntimeError(f"Ollama query embedding failed: {exc}") from exc

        log_timing(
            "embedding",
            model=self.model,
            chars=len(text),
            total_ms=elapsed_ms(started),
            status="ok",
        )

        embedding = response.json().get("embedding")
        if not isinstance(embedding, list):
            raise RuntimeError("Ollama returned an invalid embedding response.")

        if len(embedding) > self.storage_dimension:
            raise RuntimeError(
                f"Embedding has {len(embedding)} dimensions, which exceeds "
                f"the {self.storage_dimension}-dimension database column."
            )

        embedding.extend([0.0] * (self.storage_dimension - len(embedding)))

        return "[" + ",".join(str(float(v)) for v in embedding) + "]"
