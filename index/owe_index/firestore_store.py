"""Firestore implementation of the index store."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from owe_index.config import DISTANCE_MEASURE, EMBEDDING_DIMENSION, IndexSettings
from owe_index.embedding import check_vectors
from owe_index.schema import (
    FIELD_EMBEDDING,
    FIELD_TEXT,
    FIELD_TITLE,
    FIELD_URL,
    FIELD_URL_HASH,
    PAGE_FIELD_CHUNK_COUNT,
    PAGE_FIELD_CONTENT_HASH,
    PAGE_FIELD_FINGERPRINT,
    PAGE_FIELD_LAST_INDEXED,
    PAGE_FIELD_URL,
    PageState,
    SearchHit,
    chunk_doc_id,
    chunk_document,
    page_doc_id,
    url_id_prefix,
)
from owe_index.store import ReplaceResult

# Firestore allows 500 writes per batch.
_BATCH_LIMIT = 499


def _client(settings: IndexSettings) -> Any:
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

    def __init__(self, settings: IndexSettings, *, client: Any | None = None) -> None:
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

        if len(query_vector) != EMBEDDING_DIMENSION:
            raise ValueError(
                f"Query vector has {len(query_vector)} dimensions; "
                f"the index requires {EMBEDDING_DIMENSION}."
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

    def __init__(self, settings: IndexSettings, *, client: Any | None = None) -> None:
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
        check_vectors(embeddings, len(chunks))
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

    def record_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        self._runs.document(run_id).set(dict(summary))

    def latest_run(self) -> dict[str, Any] | None:
        """The most recently finished run's summary, or ``None`` if none is recorded."""
        query = self._runs.order_by("finished_at", direction="DESCENDING").limit(1)
        for doc in query.stream():
            return doc.to_dict() or {}
        return None
