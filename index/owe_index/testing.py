"""Offline stand-ins for the embedding service and the usage log.

Tests in all three packages use these, so nothing calls a paid model. The
in-memory Firestore client is ``owe_index.stores.firestore_fake``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.usage import BUDGET_PURPOSES, ModelCall, check_calls


class FakeEmbedder:
    """Deterministic bag-of-words embedding at the index's vector size.

    Texts that share words get similar vectors, which is enough for a fixture
    page to be the nearest match to a question about it.
    """

    model = "fake-bag-of-words"

    def __init__(self, dimension: int = EMBEDDING_DIMENSION) -> None:
        self.dimension = dimension
        self.document_calls = 0
        self.query_calls = 0
        self.texts_embedded = 0

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            slot = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            vector[slot % self.dimension] += 1.0
        return vector

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_calls += 1
        self.texts_embedded += len(texts)
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        return self._embed(text)


class FailingEmbedder(FakeEmbedder):
    """Fails for any batch containing one of the given substrings."""

    def __init__(self, fail_on: Sequence[str]) -> None:
        super().__init__()
        self.fail_on = tuple(fail_on)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if any(marker in text for text in texts for marker in self.fail_on):
            raise RuntimeError("simulated embedding outage")
        return super().embed_documents(texts)


@dataclass
class LoggedQuestion:
    asked_at: datetime
    question: str
    outcome: str
    coverage_score: int | None
    calls: list[ModelCall] = field(default_factory=list)


class MemoryUsageLog:
    """A usage log kept in memory, with the PostgreSQL log's behaviour."""

    def __init__(self) -> None:
        self.questions: list[LoggedQuestion] = []

    def answering_cost_since(self, since: datetime) -> Decimal:
        return sum(
            (
                call.cost_usd
                for entry in self.questions
                if entry.asked_at >= since
                for call in entry.calls
                if call.purpose in BUDGET_PURPOSES and call.cost_usd is not None
            ),
            Decimal(0),
        )

    def record(
        self,
        *,
        question: str,
        outcome: str,
        coverage_score: int | None,
        calls: Sequence[ModelCall],
        asked_at: datetime | None = None,
    ) -> None:
        check_calls(calls)
        self.questions.append(
            LoggedQuestion(
                asked_at or datetime.now(UTC), question, outcome, coverage_score, list(calls)
            )
        )
