"""Which store and which embedder this deployment uses.

The Index Builder and the Answering Engine call ``IndexSettings.from_env()``
and then ``embedder()``, ``reader()``, or ``writer()``. Neither names a
database or a model, so adding a store or an embedder changes this file and
``stores/`` or ``embedders/``, and nothing in either subsystem.

Today there is one of each, Firestore and Google GenAI, chosen by the
environment variables read below.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from owe_index.embedders.genai import EMBEDDING_DIMENSION, GenAIEmbedder
from owe_index.embedding import Embedder
from owe_index.store import IndexReader, IndexWriter
from owe_index.stores.firestore import (
    DEFAULT_COLLECTION,
    FirestoreIndexReader,
    FirestoreIndexWriter,
    FirestoreSettings,
)


class ConfigError(RuntimeError):
    """A required setting is missing."""


@dataclass(frozen=True)
class IndexSettings:
    """Where the index lives, and the key used to embed."""

    store: FirestoreSettings
    api_key: str = ""

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, require_api_key: bool = True
    ) -> IndexSettings:
        env = os.environ if env is None else env
        project_id = (env.get("GCP_PROJECT_ID") or "").strip()
        api_key = (env.get("GOOGLE_API_KEY") or "").strip()
        collection = (env.get("FIRESTORE_COLLECTION") or "").strip() or DEFAULT_COLLECTION

        missing = []
        if not project_id:
            missing.append("GCP_PROJECT_ID")
        if require_api_key and not api_key:
            missing.append("GOOGLE_API_KEY")
        if missing:
            raise ConfigError("Missing required environment variable(s): " + ", ".join(missing))

        store = FirestoreSettings(
            project_id=project_id,
            dimension=EMBEDDING_DIMENSION,
            collection=collection,
            pages_collection=(env.get("FIRESTORE_PAGES_COLLECTION") or "").strip()
            or f"{collection}-pages",
            runs_collection=(env.get("FIRESTORE_RUNS_COLLECTION") or "").strip()
            or f"{collection}-runs",
        )
        return cls(store=store, api_key=api_key)

    def embedder(self) -> Embedder:
        return GenAIEmbedder(self.api_key)

    def reader(self) -> IndexReader:
        return FirestoreIndexReader(self.store)

    def writer(self) -> IndexWriter:
        return FirestoreIndexWriter(self.store)
