"""Firestore implementation of the index store.

The live index: the ``osu-knowledge`` collections in Google Cloud project
``osu-genesis-hub``. Chunk documents keep the exact shape and IDs the index has
had since it was first built, so code from before and after the restructure
reads and replaces the same documents.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from owe_index.embedding import check_vectors
from owe_index.schema import PageState, SearchHit
from owe_index.store import ReplaceResult

DISTANCE_MEASURE = "COSINE"
DEFAULT_COLLECTION = "osu-knowledge"


@dataclass(frozen=True)
class FirestoreSettings:
    """Where the index lives in Firestore, and the vector size its vector index holds.

    ``collection`` holds the chunks (the vectors the answering engine searches).
    ``pages_collection`` holds one small document per indexed page with its
    content hash, which lets a run skip pages that have not changed.
    ``runs_collection`` holds one document per index-builder run, which is what
    a freshness check reads. ``dimension`` must equal the embedder's.
    """

    project_id: str
    dimension: int
    collection: str = DEFAULT_COLLECTION
    pages_collection: str = f"{DEFAULT_COLLECTION}-pages"
    runs_collection: str = f"{DEFAULT_COLLECTION}-runs"

    def __str__(self) -> str:
        return f"Firestore collection {self.collection}"


# -- Chunk documents (collection: FirestoreSettings.collection) ---------------
FIELD_URL = "url"
FIELD_TITLE = "title"
FIELD_TEXT = "text"
FIELD_LAST_CRAWLED = "last_crawled"
FIELD_URL_HASH = "url_hash"
FIELD_CHUNK_INDEX = "chunk_index"
FIELD_EMBEDDING = "embedding"

CHUNK_FIELDS = (
    FIELD_URL,
    FIELD_TITLE,
    FIELD_TEXT,
    FIELD_LAST_CRAWLED,
    FIELD_URL_HASH,
    FIELD_CHUNK_INDEX,
    FIELD_EMBEDDING,
)

# -- Page-state documents (collection: FirestoreSettings.pages_collection) ----
PAGE_FIELD_URL = "url"
PAGE_FIELD_CONTENT_HASH = "content_hash"
PAGE_FIELD_FINGERPRINT = "index_fingerprint"
PAGE_FIELD_CHUNK_COUNT = "chunk_count"
PAGE_FIELD_LAST_INDEXED = "last_indexed"
PAGE_FIELD_MISSED_SWEEPS = "missed_sweeps"


def url_id_prefix(url: str) -> str:
    """Short deterministic prefix for a URL, used in chunk document IDs."""
    return hashlib.md5(url.encode()).hexdigest()[:12]


def chunk_doc_id(url: str, chunk_index: int) -> str:
    """Chunk document ID: ``{md5(url)[:12]}#{chunk_index}``."""
    return f"{url_id_prefix(url)}#{chunk_index}"


def page_doc_id(url: str) -> str:
    """Page-state document ID: the full SHA-256 of the URL."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def chunk_document(
    *,
    url: str,
    title: str,
    text: str,
    chunk_index: int,
    embedding: Any,
    last_crawled: str,
) -> dict[str, Any]:
    """The stored form of one chunk. ``embedding`` is the store's vector value."""
    return {
        FIELD_URL: url,
        FIELD_TITLE: title,
        FIELD_TEXT: text,
        FIELD_LAST_CRAWLED: last_crawled,
        FIELD_URL_HASH: url_id_prefix(url),
        FIELD_CHUNK_INDEX: chunk_index,
        FIELD_EMBEDDING: embedding,
    }


# Firestore allows 500 writes per batch.
_BATCH_LIMIT = 499


def _client(settings: FirestoreSettings) -> Any:
    from google.cloud import firestore  # imported on first use to keep start-up fast

    return firestore.Client(project=settings.project_id)


def _vector(values: Sequence[float]) -> Any:
    from google.cloud.firestore_v1.vector import Vector

    return Vector(list(values))


def _equals(field: str, value: Any) -> Any:
    from google.cloud.firestore_v1.base_query import FieldFilter

    return FieldFilter(field, "==", value)


class FirestoreIndexReader:
    """Search only. This class has no method that writes."""

    def __init__(self, settings: FirestoreSettings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client
        self._collection: Any | None = None

    def _get_collection(self) -> Any:
        if self._collection is None:
            if self._client is None:
                self._client = _client(self._settings)
            self._collection = self._client.collection(self._settings.collection)
        return self._collection

    def search(self, query_vector: Sequence[float], top_k: int) -> list[SearchHit]:
        from google.cloud.firestore_v1.base_vector_query import DistanceMeasure

        if len(query_vector) != self._settings.dimension:
            raise ValueError(
                f"Query vector has {len(query_vector)} dimensions; "
                f"the index requires {self._settings.dimension}."
            )
        query = self._get_collection().find_nearest(
            vector_field=FIELD_EMBEDDING,
            query_vector=_vector(query_vector),
            distance_measure=getattr(DistanceMeasure, DISTANCE_MEASURE),
            limit=top_k,
        )
        hits = []
        for doc in query.stream():
            data = doc.to_dict() or {}
            hits.append(
                SearchHit(
                    text=data.get(FIELD_TEXT, ""),
                    url=data.get(FIELD_URL, ""),
                    title=data.get(FIELD_TITLE, ""),
                )
            )
        return hits


class FirestoreIndexWriter:
    """Writes chunks, page hashes, and run records. Used only by the index builder."""

    def __init__(self, settings: FirestoreSettings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client if client is not None else _client(settings)
        self._chunks = self._client.collection(settings.collection)
        self._pages = self._client.collection(settings.pages_collection)
        self._runs = self._client.collection(settings.runs_collection)

    def load_page_states(self) -> dict[str, PageState]:
        states: dict[str, PageState] = {}
        for doc in self._pages.stream():
            data = doc.to_dict() or {}
            url = data.get(PAGE_FIELD_URL)
            if not url:
                continue
            states[url] = PageState(
                url=url,
                content_hash=data.get(PAGE_FIELD_CONTENT_HASH, ""),
                index_fingerprint=data.get(PAGE_FIELD_FINGERPRINT, ""),
                chunk_count=int(data.get(PAGE_FIELD_CHUNK_COUNT, 0) or 0),
                last_indexed=data.get(PAGE_FIELD_LAST_INDEXED, ""),
                missed_sweeps=int(data.get(PAGE_FIELD_MISSED_SWEEPS, 0) or 0),
            )
        return states

    def replace_page(
        self,
        *,
        url: str,
        title: str,
        chunks: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        content_hash: str,
        index_fingerprint: str,
    ) -> ReplaceResult:
        check_vectors(embeddings, len(chunks), self._settings.dimension)
        now = datetime.now(UTC).isoformat()

        # 1. Write the new chunks. IDs are deterministic, so chunk i overwrites
        #    the old chunk i and the page is never missing from the index.
        new_ids: set[str] = set()
        batch = self._client.batch()
        pending = 0
        for i, (text, embedding) in enumerate(zip(chunks, embeddings, strict=True)):
            doc_id = chunk_doc_id(url, i)
            new_ids.add(doc_id)
            batch.set(
                self._chunks.document(doc_id),
                chunk_document(
                    url=url,
                    title=title,
                    text=text,
                    chunk_index=i,
                    embedding=_vector(embedding),
                    last_crawled=now,
                ),
            )
            pending += 1
            if pending == _BATCH_LIMIT:
                batch.commit()
                batch, pending = self._client.batch(), 0
        if pending:
            batch.commit()

        # 2. Delete chunks left over from a longer previous version of the page.
        #    The URL is compared as well, because the ID prefix is a short hash.
        stale = [
            doc.reference
            for doc in self._chunks.where(filter=_equals(FIELD_URL_HASH, url_id_prefix(url)))
            .select([FIELD_URL])
            .stream()
            if doc.id not in new_ids and (doc.to_dict() or {}).get(FIELD_URL) == url
        ]
        for start in range(0, len(stale), _BATCH_LIMIT):
            batch = self._client.batch()
            for ref in stale[start : start + _BATCH_LIMIT]:
                batch.delete(ref)
            batch.commit()

        # 3. Record the page's hash last. If anything above failed, no hash is
        #    stored and the next run processes the page again.
        self._pages.document(page_doc_id(url)).set(
            {
                PAGE_FIELD_URL: url,
                PAGE_FIELD_CONTENT_HASH: content_hash,
                PAGE_FIELD_FINGERPRINT: index_fingerprint,
                PAGE_FIELD_CHUNK_COUNT: len(chunks),
                PAGE_FIELD_LAST_INDEXED: now,
            }
        )
        return ReplaceResult(written=len(chunks), deleted=len(stale))

    def remove_page(self, url: str) -> int:
        """Delete the page's chunks, then its record, so a failure leaves the record."""
        chunks = [
            doc.reference
            for doc in self._chunks.where(filter=_equals(FIELD_URL_HASH, url_id_prefix(url)))
            .select([FIELD_URL])
            .stream()
            if (doc.to_dict() or {}).get(FIELD_URL) == url
        ]
        for start in range(0, len(chunks), _BATCH_LIMIT):
            batch = self._client.batch()
            for ref in chunks[start : start + _BATCH_LIMIT]:
                batch.delete(ref)
            batch.commit()
        self._pages.document(page_doc_id(url)).delete()
        return len(chunks)

    def set_missed_sweeps(self, counts: Mapping[str, int]) -> None:
        states = self.load_page_states() if counts else {}
        for url, missed in counts.items():
            state = states.get(url)
            if state is None:
                continue
            self._pages.document(page_doc_id(url)).set(
                {
                    PAGE_FIELD_URL: url,
                    PAGE_FIELD_CONTENT_HASH: state.content_hash,
                    PAGE_FIELD_FINGERPRINT: state.index_fingerprint,
                    PAGE_FIELD_CHUNK_COUNT: state.chunk_count,
                    PAGE_FIELD_LAST_INDEXED: state.last_indexed,
                    PAGE_FIELD_MISSED_SWEEPS: int(missed),
                }
            )

    def record_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        self._runs.document(run_id).set(dict(summary))

    def recent_runs(self, limit: int = 60) -> list[dict[str, Any]]:
        """The most recently finished runs' summaries, newest first."""
        query = self._runs.order_by("finished_at", direction="DESCENDING").limit(limit)
        return [doc.to_dict() or {} for doc in query.stream()]

    def begin_run(self) -> bool:
        """Always claimed: Firestore has no lock, and ``etl.yml`` runs one job at a time."""
        return True

    def end_run(self) -> None:
        return None
