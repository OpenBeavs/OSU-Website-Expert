"""The embedder's side of the contract: what the index needs from any embedding model.

Pages and questions go through the same embedder, so a question is always
compared with vectors made by the model that built the index. The model and
its vector size belong to the embedder (``embedders/``); the store refuses a
vector of any other size.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


class EmbeddingError(RuntimeError):
    """The embedding service returned something the index cannot store."""


@runtime_checkable
class Embedder(Protocol):
    model: str
    dimension: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def check_vectors(vectors: Sequence[Sequence[float]], expected_count: int, dimension: int) -> None:
    """Refuse vectors that would not match the index."""
    if len(vectors) != expected_count:
        raise EmbeddingError(f"Asked for {expected_count} embedding(s), received {len(vectors)}.")
    for vector in vectors:
        if len(vector) != dimension:
            raise EmbeddingError(
                f"Embedding has {len(vector)} dimensions; the index requires {dimension}."
            )
