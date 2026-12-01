"""Embedding settings and where the index lives.

These constants are the single definition. A question embedded with a
different model or size than the pages were is compared against vectors it
cannot match, and the search returns wrong passages with no error. Changing
either one means rebuilding the whole index before the answering engine uses
the new value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIMENSION = 768  # must equal the Firestore vector index's dimension
EMBEDDING_BATCH_SIZE = 100  # Google GenAI's maximum texts per request
DISTANCE_MEASURE = "COSINE"

DEFAULT_COLLECTION = "osu-knowledge"


class ConfigError(RuntimeError):
    """A required setting is missing."""


@dataclass(frozen=True)
class IndexSettings:
    """Where the index lives and the key used to embed.

    ``collection`` holds the chunks (the vectors the answering engine searches).
    ``pages_collection`` holds one small document per indexed page with its
    content hash, which lets a run skip pages that have not changed.
    ``runs_collection`` holds one document per index-builder run, which is what
    a freshness check reads.
    """

    project_id: str
    collection: str = DEFAULT_COLLECTION
    pages_collection: str = f"{DEFAULT_COLLECTION}-pages"
    runs_collection: str = f"{DEFAULT_COLLECTION}-runs"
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

        return cls(
            project_id=project_id,
            collection=collection,
            pages_collection=(env.get("FIRESTORE_PAGES_COLLECTION") or "").strip()
            or f"{collection}-pages",
            runs_collection=(env.get("FIRESTORE_RUNS_COLLECTION") or "").strip()
            or f"{collection}-runs",
            api_key=api_key,
        )
