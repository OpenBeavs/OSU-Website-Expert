"""Offline stand-ins for the embedding service and the usage log.

Tests in all three packages use these, so nothing calls a paid model. The
in-memory Firestore client is ``owe_index.stores.firestore_fake``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.usage import (
    BUDGET_PURPOSES,
    OUTCOME_REFUSED_BUDGET,
    BudgetStop,
    ModelCall,
    PurposeTotals,
    UsageTotals,
    check_calls,
)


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
        self.other_calls: list[tuple[datetime, ModelCall]] = []  # calls with no question
        self.summaries: list[dict[str, Any]] = []

    def _calls(self) -> list[tuple[datetime, ModelCall]]:
        asked = [(entry.asked_at, call) for entry in self.questions for call in entry.calls]
        return asked + self.other_calls

    def answering_cost_since(self, since: datetime) -> Decimal:
        return sum(
            (
                call.cost_usd
                for called_at, call in self._calls()
                if called_at >= since
                and call.purpose in BUDGET_PURPOSES
                and call.cost_usd is not None
            ),
            Decimal(0),
        )

    def record_calls(self, calls: Sequence[ModelCall], called_at: datetime | None = None) -> None:
        check_calls(calls)
        self.other_calls += [(called_at or datetime.now(UTC), call) for call in calls]

    def usage_between(self, start: datetime, end: datetime) -> UsageTotals:
        asked = sorted(
            (entry for entry in self.questions if start <= entry.asked_at < end),
            key=lambda entry: entry.asked_at,
        )
        questions: dict[str, int] = {}
        stops: list[BudgetStop] = []
        previous = ""
        for entry in asked:
            questions[entry.outcome] = questions.get(entry.outcome, 0) + 1
            if entry.outcome == OUTCOME_REFUSED_BUDGET:
                if previous == OUTCOME_REFUSED_BUDGET:
                    last = stops[-1]
                    stops[-1] = BudgetStop(last.first_refusal, entry.asked_at, last.refused + 1)
                else:
                    stops.append(BudgetStop(entry.asked_at, entry.asked_at, 1))
            previous = entry.outcome
        totals: dict[str, PurposeTotals] = {}
        for called_at, call in self._calls():
            if not start <= called_at < end:
                continue
            so_far = totals.get(call.purpose, PurposeTotals(call.purpose))
            totals[call.purpose] = PurposeTotals(
                purpose=call.purpose,
                calls=so_far.calls + 1,
                input_tokens=so_far.input_tokens + call.input_tokens,
                cached_input_tokens=so_far.cached_input_tokens + call.cached_input_tokens,
                output_tokens=so_far.output_tokens + call.output_tokens,
                cost_usd=so_far.cost_usd + (call.cost_usd or Decimal(0)),
                unpriced_calls=so_far.unpriced_calls + (call.cost_usd is None),
            )
        return UsageTotals(
            questions=questions,
            purposes=[totals[purpose] for purpose in sorted(totals)],
            budget_stops=stops,
        )

    def write_summary(
        self,
        summary: Mapping[str, Any],
        *,
        period_start: datetime,
        period_end: datetime,
        written_at: datetime | None = None,
    ) -> None:
        self.summaries.append(dict(summary))

    def recent_summaries(self, limit: int = 10) -> list[dict[str, Any]]:
        return list(reversed(self.summaries))[:limit]

    def delete_older_than(self, days: int) -> int:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        kept = [entry for entry in self.questions if entry.asked_at >= cutoff]
        # As in PostgreSQL, a deleted question's Model calls are kept.
        for entry in self.questions:
            if entry.asked_at < cutoff:
                self.other_calls += [(entry.asked_at, call) for call in entry.calls]
        deleted = len(self.questions) - len(kept)
        self.questions = kept
        return deleted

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
