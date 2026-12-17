"""Google GenAI embeddings, with their default model and vector size defined below.

A deployment's configuration file may name another model or size
(``owe_index.config``); these constants are what it gets otherwise, and what
the live index was built with. A question embedded with a
different model or size than the pages were is compared against vectors it
cannot match, and the search returns wrong passages with no error. Changing
either one means rebuilding the whole index before the answering engine uses
the new value.
"""

from __future__ import annotations

from collections.abc import Sequence
from threading import Lock
from typing import Any

from owe_index.embedding import check_vectors

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIMENSION = 768  # must equal the Firestore vector index's dimension
EMBEDDING_BATCH_SIZE = 100  # Google GenAI's maximum texts per request


class GenAIEmbedder:
    """Embeds with Google GenAI using the index's model and vector size."""

    def __init__(
        self,
        api_key: str = "",
        *,
        model: str = EMBEDDING_MODEL,
        dimension: int = EMBEDDING_DIMENSION,
        client: Any | None = None,
    ) -> None:
        self.model = model
        self.dimension = dimension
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
            model=self.model,
            contents=list(texts),
            config={"output_dimensionality": self.dimension},
        )
        vectors = [list(e.values) for e in result.embeddings]
        check_vectors(vectors, len(texts), self.dimension)
        return vectors

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            vectors.extend(self._embed(texts[start : start + EMBEDDING_BATCH_SIZE]))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]
