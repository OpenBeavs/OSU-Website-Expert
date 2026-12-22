"""The usage command: the summary the administrators poll (Q13, Q5)."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from owe_index import ModelCall
from owe_index.stores.firestore import FirestoreIndexWriter
from owe_index.testing import MemoryUsageLog
from owe_index_builder import cli
from owe_index_builder.integrate.summary import refresh_status

from .conftest import SETTINGS


def hours_ago(hours: float) -> datetime:
    return datetime.now(UTC) - timedelta(hours=hours)


def run_record(hours: float, *, scope="full", status="ok", **more) -> dict:
    finished = hours_ago(hours)
    return {
        "status": status, "scope": scope, "updated": 3, "unchanged": 40, "failed": 0,
        "crawl_failed": 0, "started_at": (finished - timedelta(minutes=5)).isoformat(),
        "finished_at": finished.isoformat(), **more,
    }  # fmt: skip


def priced(purpose: str, dollars: str) -> ModelCall:
    return ModelCall(
        purpose=purpose, provider="azure-openai", model="gpt-4.1-mini", input_tokens=1000,
        cached_input_tokens=0, output_tokens=100, cost_usd=Decimal(dollars),
    )  # fmt: skip


@pytest.fixture
def deployment(monkeypatch, tmp_path, client):
    """The command line over an in-memory store and usage log."""
    writer = FirestoreIndexWriter(SETTINGS, client=client)
    usage = MemoryUsageLog()
    config = tmp_path / "owe.toml"
    config.write_text(
        "[question_log]\nretention_days = 30\n[answering]\ndaily_budget_usd = 250\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("OWE_CONFIG", str(config))
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)  # the command embeds nothing
    monkeypatch.setattr(cli, "_open_store", lambda settings: writer)
    monkeypatch.setattr(cli, "_open_usage", lambda settings: usage)
    return writer, usage


def test_the_summary_is_written_to_the_store_and_printed_as_written(deployment, capsys, tmp_path):
    writer, usage = deployment
    writer.record_run("weekly", run_record(30, mode="weekly", removed=2))
    writer.record_run(
        "daily", run_record(3, scope="daily", mode="daily", ingestion={"cost_usd": "0.004500"})
    )
    usage.record(
        question="When does the cafe open?", outcome="answered", coverage_score=2,
        calls=[priced("coverage_score", "0.10"), priced("answer", "0.25")], asked_at=hours_ago(2),
    )  # fmt: skip
    usage.record(
        question="Where can I park?", outcome="refused_budget", coverage_score=None, calls=[],
        asked_at=hours_ago(1),
    )  # fmt: skip
    usage.record_calls(
        [ModelCall(purpose="ingestion", provider="google-genai", model="e", input_tokens=30_000)],
        hours_ago(3),
    )
    as_json = tmp_path / "usage.json"

    assert cli.main(["usage", "--json", str(as_json)]) == 0

    (summary,) = usage.summaries
    assert summary == json.loads(as_json.read_text(encoding="utf-8"))
    # A summary of the log, marked as such, and no part of the log itself.
    assert summary["record_type"] == "usage_summary"
    assert len(usage.questions) == 2 and len(usage.other_calls) == 1
    # It opens with the refresh status (Q5).
    assert next(iter(summary)) == "record_type" and list(summary)[1] == "refresh"
    assert summary["refresh"]["ok"] is True and summary["refresh"]["last_refresh_scope"] == "daily"
    assert summary["questions"] == {
        "total": 2,
        "by_outcome": {"answered": 1, "refused_budget": 1},
    }
    assert summary["answering"]["cost_usd_in_period"] == "0.35"
    assert summary["answering"]["cost_usd_preceding_24_hours"] == "0.35"
    assert summary["answering"]["daily_budget_usd"] == 250
    (stop,) = summary["answering"]["budget_stops"]
    assert stop["questions_refused"] == 1
    by_purpose = {calls["purpose"]: calls for calls in summary["model_calls"]}
    assert by_purpose["answer"]["counts_toward_budget"] is True
    assert by_purpose["ingestion"]["counts_toward_budget"] is False
    assert by_purpose["ingestion"]["unpriced_calls"] == 1  # unknown, not zero
    # Only the run that finished within the period is listed: the first summary covers 12 hours.
    (run,) = summary["index_builder_runs"]
    assert (run["mode"], run["status"], run["updated"]) == ("daily", "ok", 3)

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("OWE usage summary: ")
    assert lines[1].startswith("  Refresh:           OK: a refresh succeeded in the last 36 hours")
    assert "Questions:         2 (answered 1, refused_budget 1)" in out
    assert (
        "$0.35 in this period; $0.35 in the preceding 24 hours, against a budget of $250.00" in out
    )
    assert "Budget stop:       1 question(s) refused" in out
    assert "1 call(s) have no price configured (outside the answering budget)" in out
    assert "daily  ok: updated 3, unchanged 40, removed 0, failed 0, embedding $0.004500" in out


def test_a_stopped_refresh_is_the_first_thing_the_summary_says(deployment, capsys):
    writer, _ = deployment
    writer.record_run("weekly", run_record(60))
    writer.record_run("seeds", run_record(2, scope="seeds"))  # the job ran; nothing was refreshed
    writer.record_run("failed", run_record(1, status="failed"))

    assert cli.main(["usage"]) == 0  # the summary was written; it is the summary that reports

    refresh = capsys.readouterr().out.splitlines()[1]
    assert "STALE: no refresh has succeeded in the last 36 hours" in refresh
    assert "finished 60.0 hours ago" in refresh


def test_with_no_run_on_record_the_refresh_is_stale(deployment, capsys):
    assert cli.main(["usage"]) == 0
    out = capsys.readouterr().out
    assert "STALE" in out.splitlines()[1] and "no successful refresh is on record" in out
    assert "Index Builder runs: none finished in this period" in out


def test_each_summary_starts_where_the_last_one_ended(deployment):
    _, usage = deployment
    usage.record(question="q1", outcome="answered", coverage_score=2, calls=[],
                 asked_at=hours_ago(30))  # fmt: skip

    assert cli.main(["usage"]) == 0
    time.sleep(0.05)  # the clock must move between the summary, the question, and the next
    usage.record(question="q2", outcome="answered", coverage_score=2, calls=[])
    time.sleep(0.05)
    assert cli.main(["usage"]) == 0

    first, second = usage.summaries
    # The first covers the 12 hours before it, so the question asked 30 hours ago is outside it.
    assert first["questions"]["total"] == 0
    assert second["period_start"] == first["period_end"]
    assert second["questions"]["total"] == 1


def test_questions_older_than_the_retention_are_deleted_and_the_summary_says_how_many(
    deployment, capsys
):
    _, usage = deployment
    usage.record(question="old", outcome="answered", coverage_score=2,
                 calls=[priced("answer", "0.25")], asked_at=hours_ago(31 * 24))  # fmt: skip
    usage.record(question="recent", outcome="answered", coverage_score=2, calls=[],
                 asked_at=hours_ago(29 * 24))  # fmt: skip

    assert cli.main(["usage"]) == 0

    assert [q.question for q in usage.questions] == ["recent"]
    assert usage.summaries[0]["question_log"] == {"retention_days": 30, "questions_deleted": 1}
    assert "1 question(s) older than 30 days deleted" in capsys.readouterr().out
    # What the deleted question cost is kept.
    assert [call.cost_usd for _, call in usage.other_calls] == [Decimal("0.25")]


def test_a_store_with_no_usage_log_is_reported_and_nothing_is_written(
    deployment, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "_open_usage", lambda settings: settings.usage_reports())
    assert cli.main(["usage"]) == 1
    assert "the Firestore store keeps no usage log" in capsys.readouterr().out


def test_a_summary_that_cannot_be_written_is_a_failure(deployment, monkeypatch, capsys):
    _, usage = deployment

    def refuse(*args, **kwargs):
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(usage, "write_summary", refuse)
    assert cli.main(["usage"]) == 1
    assert "USAGE NOT WRITTEN: database unreachable" in capsys.readouterr().out


# -- what counts as a refresh ---------------------------------------------------


@pytest.mark.parametrize(
    ("run", "ok"),
    [
        (run_record(5), True),
        (run_record(5, scope="daily"), True),
        (run_record(5, status="partial"), True),
        (run_record(37), False),
        (run_record(5, scope="limited"), False),
        (run_record(5, scope="seeds"), False),
        (run_record(5, status="failed"), False),
        (run_record(5, status="skipped"), False),
        (run_record(5, dry_run=True), False),
    ],
)
def test_a_refresh_is_a_full_or_daily_run_that_succeeded_in_the_last_36_hours(run, ok):
    assert refresh_status([run])["ok"] is ok


def test_freshness_counts_a_daily_run_as_a_refresh(deployment, capsys):
    writer, _ = deployment
    writer.record_run("daily", run_record(2, scope="daily", updated=1, unchanged=0))
    assert cli.main(["freshness"]) == 0
    assert "KNOWLEDGE FRESH" in capsys.readouterr().out
