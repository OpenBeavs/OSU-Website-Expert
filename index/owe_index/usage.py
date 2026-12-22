"""The usage log: what the OWE was asked, which Models it called, and what they cost.

The Answering Engine writes one entry per question and reads the cost of the
preceding 24 hours before it answers (Design Brief, "Budget" and "Log"). Each
Model call is recorded under a purpose, and the purposes are kept apart:

    coverage_score      the call that scores the passages (and each retry)
    answer              the call that writes the reply (and each retry)
    question_embedding  embedding the question
    ingestion           the Index Builder's calls

Only ``coverage_score`` and ``answer`` count toward the answering budget.
Question embeddings are logged apart from them until their treatment is
decided, and ingestion is outside the budget by design, so a refresh can
never use up the day's answering.

The log itself is the per-question and per-call records. The usage command
reads them over a period and writes a *usage summary*, a separate record kept
for the administrators to read (``UsageReports``).

A cost of ``None`` means no price is configured for that Model. It is never
read as zero: a call that counts toward the budget cannot be recorded without
a cost.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

PURPOSE_COVERAGE_SCORE = "coverage_score"
PURPOSE_ANSWER = "answer"
PURPOSE_QUESTION_EMBEDDING = "question_embedding"
PURPOSE_INGESTION = "ingestion"

# The purposes whose cost counts toward the answering budget.
BUDGET_PURPOSES = (PURPOSE_COVERAGE_SCORE, PURPOSE_ANSWER)

OUTCOME_ANSWERED = "answered"  # coverage score 2
OUTCOME_PARTLY_ANSWERED = "partly_answered"  # coverage score 1
OUTCOME_NO_ANSWER = "no_answer"  # coverage score 0
OUTCOME_REFUSED_BUDGET = "refused_budget"  # the budget stopped answering
OUTCOME_FAILED = "failed"


@dataclass(frozen=True)
class ModelCall:
    """One call to a Model, with the tokens it reported and what they cost."""

    purpose: str
    provider: str
    model: str
    input_tokens: int = 0  # all input tokens, cached ones included
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal | None = None  # None: no price is configured
    estimated: bool = False  # the tokens were estimated, not reported by the Model


def check_calls(calls: Sequence[ModelCall]) -> None:
    """Refuse a budgeted call with no cost, which a sum would count as free."""
    for call in calls:
        if call.purpose in BUDGET_PURPOSES and call.cost_usd is None:
            raise ValueError(
                f"A {call.purpose} call to {call.model} has no cost. Calls that count toward "
                "the answering budget must be priced."
            )


@runtime_checkable
class UsageLog(Protocol):
    def answering_cost_since(self, since: datetime) -> Decimal:
        """The cost, in US dollars, of the budgeted calls made at or after ``since``."""
        ...

    def record(
        self,
        *,
        question: str,
        outcome: str,
        coverage_score: int | None,
        calls: Sequence[ModelCall],
        asked_at: datetime | None = None,
    ) -> None:
        """Record one question, its outcome, and every Model call made for it."""
        ...


@dataclass(frozen=True)
class PurposeTotals:
    """The Model calls made for one purpose over a period."""

    purpose: str
    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)  # of the priced calls
    unpriced_calls: int = 0  # calls with no price configured; their cost is unknown, not zero


@dataclass(frozen=True)
class BudgetStop:
    """A run of questions the budget refused, with no other question between them."""

    first_refusal: datetime
    last_refusal: datetime
    refused: int


@dataclass(frozen=True)
class UsageTotals:
    """What the log holds for a period."""

    questions: dict[str, int] = field(default_factory=dict)  # outcome -> count
    purposes: list[PurposeTotals] = field(default_factory=list)
    budget_stops: list[BudgetStop] = field(default_factory=list)


@runtime_checkable
class UsageReports(Protocol):
    """What the Index Builder's usage command, and a run recording its cost, need."""

    def answering_cost_since(self, since: datetime) -> Decimal: ...

    def record_calls(self, calls: Sequence[ModelCall], called_at: datetime | None = None) -> None:
        """Record Model calls that belong to no question: the Index Builder's."""
        ...

    def usage_between(self, start: datetime, end: datetime) -> UsageTotals:
        """What was asked and called from ``start`` up to, not including, ``end``."""
        ...

    def write_summary(
        self,
        summary: Mapping[str, Any],
        *,
        period_start: datetime,
        period_end: datetime,
        written_at: datetime | None = None,
    ) -> None:
        """Keep one usage summary, apart from the records it was computed from."""
        ...

    def recent_summaries(self, limit: int = 10) -> list[dict[str, Any]]:
        """The usage summaries written most recently, newest first."""
        ...

    def delete_older_than(self, days: int) -> int:
        """Delete every question asked more than ``days`` days ago; return how many."""
        ...
