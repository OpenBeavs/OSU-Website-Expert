"""The one embedding path, used for pages and for questions alike."""

from __future__ import annotations

from collections.abc import Sequence
from threading import Lock
from typing import Any, Protocol, runtime_checkable

from owe_index.config import EMBEDDING_BATCH_SIZE, EMBEDDING_DIMENSION, EMBEDDING_MODEL


class EmbeddingError(RuntimeError):
    """The embedding service returned something the index cannot store."""


@runtime_checkable
class Embedder(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def check_vectors(vectors: Sequence[Sequence[float]], expected_count: int) -> None:
    """Refuse vectors that would not match the index."""
    if len(vectors) != expected_count:
        raise EmbeddingError(f"Asked for {expected_count} embedding(s), received {len(vectors)}.")
    for vector in vectors:
        if len(vector) != EMBEDDING_DIMENSION:
            raise EmbeddingError(
                f"Embedding has {len(vector)} dimensions; the index requires {EMBEDDING_DIMENSION}."
            )


class GenAIEmbedder:
    """Embeds with Google GenAI using the index's model and vector size."""

    def __init__(self, api_key: str = "", *, client: Any | None = None) -> None:
        self._api_key = api_key
        self._client = client
        self._client_lock = Lock()

    def _get_client(self) -> Any:
        # Workers share this lazy client. Losing a concurrent constructor's
        # client can close its transport while an embedding request uses it.
        with self._client_lock:
            if self._client is None:
                from google import genai  # imported on first use to keep start-up fast

                self._client = genai.Client(api_key=self._api_key)
            return self._client

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        result = self._get_client().models.embed_content(
            model=EMBEDDING_MODEL,
            contents=list(texts),
            config={"output_dimensionality": EMBEDDING_DIMENSION},
        )
        vectors = [list(e.values) for e in result.embeddings]
        check_vectors(vectors, len(texts))
        return vectors

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            vectors.extend(self._embed(texts[start : start + EMBEDDING_BATCH_SIZE]))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]
