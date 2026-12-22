"""The usage log: questions, Model calls, costs, and the sum the budget reads.

Run against the in-memory log the other packages' tests use and against
PostgreSQL (see ``conftest.py``), so the two cannot drift apart.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from owe_index import ModelCall, UsageLog, UsageReports
from owe_index.testing import MemoryUsageLog
from owe_index.usage import (
    BUDGET_PURPOSES,
    PURPOSE_ANSWER,
    PURPOSE_COVERAGE_SCORE,
    PURPOSE_INGESTION,
    PURPOSE_QUESTION_EMBEDDING,
)

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def call(purpose: str, dollars: str | None, **tokens) -> ModelCall:
    return ModelCall(
        purpose=purpose,
        provider="azure-openai",
        model="gpt-4.1-mini",
        input_tokens=tokens.get("input_tokens", 1000),
        cached_input_tokens=tokens.get("cached_input_tokens", 200),
        output_tokens=tokens.get("output_tokens", 100),
        cost_usd=None if dollars is None else Decimal(dollars),
        estimated=tokens.get("estimated", False),
    )


@pytest.fixture(params=["memory", "postgres"])
def log(request):
    if request.param == "memory":
        return SimpleNamespace(usage=MemoryUsageLog(), database=None)
    database = request.getfixturevalue("postgres")
    database.writer()  # the Index Builder creates the schema
    return SimpleNamespace(usage=database.usage_log(), database=database)


def record(usage, calls, at=NOW, outcome="answered", question="When does the cafe open?"):
    usage.record(question=question, outcome=outcome, coverage_score=2, calls=calls, asked_at=at)


def test_both_logs_satisfy_the_interface(log):
    assert isinstance(log.usage, UsageLog)


def test_an_empty_log_has_spent_nothing(log):
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal(0)


def test_the_budget_sum_counts_scoring_and_answering_calls_retries_included(log):
    record(
        log.usage,
        [
            call(PURPOSE_COVERAGE_SCORE, "0.0005"),
            call(PURPOSE_COVERAGE_SCORE, "0.0005"),  # the retry was paid for too
            call(PURPOSE_ANSWER, "0.0011"),
        ],
    )
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal("0.0021")


def test_question_embeddings_and_ingestion_are_kept_but_not_counted(log):
    record(
        log.usage,
        [
            call(PURPOSE_QUESTION_EMBEDDING, "5.00", estimated=True),
            call(PURPOSE_QUESTION_EMBEDDING, None, estimated=True),  # no price configured
            call(PURPOSE_INGESTION, "400.00"),
            call(PURPOSE_ANSWER, "0.25"),
        ],
    )
    assert BUDGET_PURPOSES == (PURPOSE_COVERAGE_SCORE, PURPOSE_ANSWER)
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal("0.25")


def test_only_calls_within_the_period_are_counted(log):
    record(log.usage, [call(PURPOSE_ANSWER, "100")], at=NOW - timedelta(hours=25))
    record(log.usage, [call(PURPOSE_ANSWER, "20")], at=NOW - timedelta(hours=24))
    record(log.usage, [call(PURPOSE_ANSWER, "3")], at=NOW - timedelta(minutes=1))

    since = NOW - timedelta(hours=24)
    assert log.usage.answering_cost_since(since) == Decimal("23")  # the boundary is inside
    assert log.usage.answering_cost_since(NOW) == Decimal("0")


def test_small_costs_add_up_exactly(log):
    # A question costs a fraction of a cent; 1,000 of them must not round away.
    for _ in range(1000):
        record(log.usage, [call(PURPOSE_ANSWER, "0.00056")])
    assert log.usage.answering_cost_since(NOW - timedelta(hours=1)) == Decimal("0.56")


def test_a_budgeted_call_with_no_cost_is_refused_and_nothing_is_recorded(log):
    with pytest.raises(ValueError, match="must be priced"):
        record(log.usage, [call(PURPOSE_ANSWER, "1.00"), call(PURPOSE_COVERAGE_SCORE, None)])
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal(0)


def test_a_question_with_no_calls_is_recorded(log):
    record(log.usage, [], outcome="refused_budget")
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal(0)


# -- what PostgreSQL keeps -----------------------------------------------------


# -- what the usage command reads and writes (Q13) ------------------------------


def test_both_logs_serve_the_usage_command(log):
    assert isinstance(log.usage, UsageReports)


def test_a_period_s_totals_count_questions_by_outcome_and_calls_by_purpose(log):
    record(log.usage, [call(PURPOSE_COVERAGE_SCORE, "0.10"), call(PURPOSE_ANSWER, "0.25")])
    record(
        log.usage,
        [call(PURPOSE_QUESTION_EMBEDDING, None, input_tokens=9, cached_input_tokens=0)],
        at=NOW + timedelta(minutes=1),
        outcome="no_answer",
    )
    record(log.usage, [call(PURPOSE_ANSWER, "5.00")], at=NOW - timedelta(hours=13))  # before
    record(log.usage, [call(PURPOSE_ANSWER, "7.00")], at=NOW + timedelta(hours=1))  # at the end

    totals = log.usage.usage_between(NOW - timedelta(hours=12), NOW + timedelta(hours=1))

    assert totals.questions == {"answered": 1, "no_answer": 1}
    by_purpose = {t.purpose: t for t in totals.purposes}
    assert set(by_purpose) == {PURPOSE_ANSWER, PURPOSE_COVERAGE_SCORE, PURPOSE_QUESTION_EMBEDDING}
    answer = by_purpose[PURPOSE_ANSWER]
    assert (answer.calls, answer.input_tokens, answer.cached_input_tokens) == (1, 1000, 200)
    assert (answer.output_tokens, answer.cost_usd, answer.unpriced_calls) == (
        100,
        Decimal("0.25"),
        0,
    )
    # A call with no price is counted as unpriced, never as free.
    embedding = by_purpose[PURPOSE_QUESTION_EMBEDDING]
    assert (embedding.calls, embedding.cost_usd, embedding.unpriced_calls) == (1, Decimal(0), 1)
    assert totals.budget_stops == []


def test_the_index_builder_s_calls_are_recorded_with_no_question_and_outside_the_budget(log):
    log.usage.record_calls(
        [call(PURPOSE_INGESTION, "0.03", input_tokens=200_000, cached_input_tokens=0)], NOW
    )

    totals = log.usage.usage_between(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
    assert totals.questions == {}
    (ingestion,) = totals.purposes
    assert (ingestion.purpose, ingestion.input_tokens) == (PURPOSE_INGESTION, 200_000)
    assert ingestion.cost_usd == Decimal("0.03")
    assert log.usage.answering_cost_since(NOW - timedelta(hours=24)) == Decimal(0)


def test_each_period_the_budget_stopped_answering_is_reported(log):
    minute = timedelta(minutes=1)
    outcomes = ["answered", "refused_budget", "refused_budget", "answered", "refused_budget"]
    for i, outcome in enumerate(outcomes):
        record(log.usage, [], at=NOW + i * minute, outcome=outcome)

    totals = log.usage.usage_between(NOW, NOW + timedelta(hours=1))

    assert totals.questions == {"answered": 2, "refused_budget": 3}
    assert [(s.first_refusal, s.last_refusal, s.refused) for s in totals.budget_stops] == [
        (NOW + minute, NOW + 2 * minute, 2),
        (NOW + 4 * minute, NOW + 4 * minute, 1),
    ]


def test_usage_summaries_are_kept_apart_from_the_log_newest_first(log):
    assert log.usage.recent_summaries() == []
    for hour in (0, 12):
        log.usage.write_summary(
            {"record_type": "usage_summary", "hour": hour},
            period_start=NOW + timedelta(hours=hour - 12),
            period_end=NOW + timedelta(hours=hour),
        )

    assert [s["hour"] for s in log.usage.recent_summaries()] == [12, 0]
    assert [s["hour"] for s in log.usage.recent_summaries(limit=1)] == [12]
    # A summary is no question and no Model call.
    totals = log.usage.usage_between(NOW - timedelta(days=1), NOW + timedelta(days=1))
    assert totals.questions == {} and totals.purposes == []


def test_postgresql_keeps_the_question_and_each_call_s_tokens_and_cost(postgres):
    postgres.writer()
    usage = postgres.usage_log()
    usage.record(
        question="When does the cafe open?",
        outcome="partly_answered",
        coverage_score=1,
        calls=[
            call(PURPOSE_QUESTION_EMBEDDING, None, input_tokens=6, cached_input_tokens=0,
                 output_tokens=0, estimated=True),
            call(PURPOSE_COVERAGE_SCORE, "0.00050000"),
            call(PURPOSE_ANSWER, "0.00110000"),
        ],
        asked_at=NOW,
    )  # fmt: skip

    assert postgres.query(
        "SELECT asked_at, question, outcome, coverage_score FROM {schema}.question_log"
    ) == [(NOW, "When does the cafe open?", "partly_answered", 1)]
    assert postgres.query(
        "SELECT purpose, provider, model, input_tokens, cached_input_tokens, output_tokens, "
        "cost_usd, estimated, called_at FROM {schema}.model_calls ORDER BY id"
    ) == [
        (PURPOSE_QUESTION_EMBEDDING, "azure-openai", "gpt-4.1-mini", 6, 0, 0, None, True, NOW),
        (PURPOSE_COVERAGE_SCORE, "azure-openai", "gpt-4.1-mini", 1000, 200, 100,
         Decimal("0.00050000"), False, NOW),
        (PURPOSE_ANSWER, "azure-openai", "gpt-4.1-mini", 1000, 200, 100,
         Decimal("0.00110000"), False, NOW),
    ]  # fmt: skip
    # Every call belongs to its question.
    assert postgres.query(
        "SELECT count(*) FROM {schema}.model_calls c JOIN {schema}.question_log q "
        "ON q.id = c.question_id"
    ) == [(3,)]


def test_questions_older_than_the_retention_are_deleted_and_their_costs_are_kept(postgres):
    postgres.writer()
    usage = postgres.usage_log()
    now = datetime.now(UTC)
    for days, question in ((91, "asked 91 days ago"), (89, "asked 89 days ago"), (0, "asked now")):
        usage.record(
            question=question,
            outcome="answered",
            coverage_score=2,
            calls=[call(PURPOSE_ANSWER, "1.00")],
            asked_at=now - timedelta(days=days),
        )

    assert usage.delete_older_than(90) == 1
    assert postgres.query("SELECT question FROM {schema}.question_log ORDER BY asked_at") == [
        ("asked 89 days ago",),
        ("asked now",),
    ]
    # The question's text is gone; what it cost is still in the usage log.
    assert postgres.query(
        "SELECT count(*), sum(cost_usd), count(question_id) FROM {schema}.model_calls"
    ) == [(3, Decimal("3.00000000"), 2)]
    assert usage.delete_older_than(90) == 0


def test_a_question_is_never_recorded_without_its_calls(postgres):
    postgres.writer()
    usage = postgres.usage_log()
    bad = ModelCall(PURPOSE_QUESTION_EMBEDDING, "p", "bad\x00model", 1, 0, 0, None)
    with pytest.raises(Exception, match="NUL"):
        usage.record(question="q", outcome="answered", coverage_score=2, calls=[bad])
    assert postgres.query("SELECT count(*) FROM {schema}.question_log") == [(0,)]
