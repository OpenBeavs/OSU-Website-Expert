"""An in-memory Firestore client for tests.

The real store classes (``FirestoreIndexReader`` / ``FirestoreIndexWriter``)
run unchanged against it, so nothing touches the network or the live index.
Only the Firestore calls the store actually makes are implemented.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any


def _cosine_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return 1.0 if norm == 0 else 1.0 - dot / norm


class _Snapshot:
    def __init__(self, reference: _DocumentRef, data: dict[str, Any]) -> None:
        self.reference = reference
        self.id = reference.id
        self._data = data

    def to_dict(self) -> dict[str, Any]:
        return dict(self._data)


class _DocumentRef:
    def __init__(self, collection: _Collection, doc_id: str) -> None:
        self._collection = collection
        self.id = doc_id

    def set(self, data: dict[str, Any]) -> None:
        self._collection._client._count("set")
        self._collection._docs[self.id] = dict(data)

    def delete(self) -> None:
        self._collection._client._count("delete")
        self._collection._docs.pop(self.id, None)


class _Query:
    def __init__(self, collection: _Collection, docs: list[tuple[str, dict[str, Any]]]) -> None:
        self._collection = collection
        self._docs = docs
        self._fields: list[str] | None = None

    def select(self, fields: Sequence[str]) -> _Query:
        self._fields = list(fields)
        return self

    def order_by(self, field: str, direction: str = "ASCENDING") -> _Query:
        self._docs = sorted(
            (item for item in self._docs if field in item[1]),
            key=lambda item: item[1][field],
            reverse=direction == "DESCENDING",
        )
        return self

    def limit(self, count: int) -> _Query:
        self._docs = self._docs[:count]
        return self

    def stream(self):
        self._collection._client._count("read", len(self._docs))
        for doc_id, data in self._docs:
            if self._fields is not None:
                data = {k: v for k, v in data.items() if k in self._fields}
            yield _Snapshot(_DocumentRef(self._collection, doc_id), data)


class _Collection:
    def __init__(self, client: FakeFirestoreClient, name: str) -> None:
        self._client = client
        self.id = name
        self._docs: dict[str, dict[str, Any]] = {}

    def document(self, doc_id: str) -> _DocumentRef:
        return _DocumentRef(self, doc_id)

    def _all(self) -> list[tuple[str, dict[str, Any]]]:
        return sorted(self._docs.items())

    def stream(self):
        return _Query(self, self._all()).stream()

    def select(self, fields: Sequence[str]) -> _Query:
        return _Query(self, self._all()).select(fields)

    def order_by(self, field: str, direction: str = "ASCENDING") -> _Query:
        return _Query(self, self._all()).order_by(field, direction)

    def where(self, *, filter: Any) -> _Query:  # noqa: A002 - Firestore's keyword
        if filter.op_string != "==":
            raise NotImplementedError("FakeFirestoreClient supports only '==' filters")
        return _Query(
            self, [(i, d) for i, d in self._all() if d.get(filter.field_path) == filter.value]
        )

    def find_nearest(
        self, *, vector_field: str, query_vector: Any, distance_measure: Any, limit: int
    ) -> _Query:
        if getattr(distance_measure, "name", str(distance_measure)) != "COSINE":
            raise NotImplementedError("FakeFirestoreClient supports only COSINE distance")
        query = list(query_vector)
        scored = []
        for doc_id, data in self._all():
            if vector_field not in data:
                continue
            stored = list(data[vector_field])
            if len(stored) != len(query):
                # Firestore rejects a query whose size differs from the index's.
                raise ValueError(
                    f"query vector has {len(query)} dimensions, stored vector has {len(stored)}"
                )
            scored.append((_cosine_distance(query, stored), doc_id, data))
        scored.sort(key=lambda item: (item[0], item[1]))
        return _Query(self, [(doc_id, data) for _, doc_id, data in scored[:limit]])


class _Batch:
    def __init__(self, client: FakeFirestoreClient) -> None:
        self._client = client
        self._ops: list[tuple[str, _DocumentRef, dict[str, Any] | None]] = []

    def set(self, reference: _DocumentRef, data: dict[str, Any]) -> None:
        self._ops.append(("set", reference, data))

    def delete(self, reference: _DocumentRef) -> None:
        self._ops.append(("delete", reference, None))

    def commit(self) -> None:
        if len(self._ops) > 500:
            raise ValueError("Firestore allows at most 500 writes per batch")
        if self._client.fail_commits:
            raise RuntimeError("simulated Firestore outage")
        for op, reference, data in self._ops:
            if op == "set":
                reference.set(data or {})
            else:
                reference.delete()
        self._ops = []


class FakeFirestoreClient:
    """In-memory Firestore client that counts reads and writes."""

    def __init__(self) -> None:
        self._collections: dict[str, _Collection] = {}
        self.counts = {"set": 0, "delete": 0, "read": 0}
        self.fail_commits = False

    def _count(self, kind: str, n: int = 1) -> None:
        self.counts[kind] += n

    @property
    def writes(self) -> int:
        return self.counts["set"] + self.counts["delete"]

    def collection(self, name: str) -> _Collection:
        return self._collections.setdefault(name, _Collection(self, name))

    def batch(self) -> _Batch:
        return _Batch(self)

    # -- helpers for assertions ------------------------------------------------
    def docs(self, name: str) -> dict[str, dict[str, Any]]:
        return dict(self.collection(name)._docs)

    def snapshot(self) -> dict[str, dict[str, dict[str, Any]]]:
        """A comparable copy of everything stored, with volatile timestamps removed."""
        volatile = {"last_crawled", "last_indexed"}
        return {
            name: {
                doc_id: {
                    k: (list(v) if k == "embedding" else v)
                    for k, v in data.items()
                    if k not in volatile
                }
                for doc_id, data in collection._docs.items()
            }
            for name, collection in self._collections.items()
        }
