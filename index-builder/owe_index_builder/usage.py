"""The usage summary the administrators poll (Q13, Q5).

The usage *log* is the record of each question and each Model call, written
as they happen. The usage command reads it over a period, from the end of the
previous summary to now, and writes one usage *summary*: a record of its own,
kept apart from the log it was computed from, and printed as written.

Every summary opens with whether a refresh has succeeded in the last 36
hours, because the administrators learn of a stopped refresh here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from owe_index.usage import BUDGET_PURPOSES, UsageTotals
from owe_index_builder.integrate.summary import STATUS_SKIPPED, refresh_status

RECORD_TYPE = "usage_summary"
DEFAULT_PERIOD = timedelta(hours=12)
BUDGET_WINDOW = timedelta(hours=24)
MAX_RUNS_LISTED = 40


def period_start(previous: Sequence[Mapping[str, Any]], now: datetime) -> datetime:
    """Where this summary begins: where the last one ended, or 12 hours ago.

    Periods never overlap and leave no gap, so every question and call is
    counted in exactly one summary.
    """
    if previous and previous[0].get("period_end"):
        try:
            return min(datetime.fromisoformat(previous[0]["period_end"]), now)
        except (TypeError, ValueError):
            pass
    return now - DEFAULT_PERIOD


def _money(amount: Decimal) -> str:
    return f"{amount:.6f}".rstrip("0").rstrip(".") if amount else "0"


def build_summary(
    *,
    now: datetime,
    start: datetime,
    runs: Sequence[Mapping[str, Any]],
    totals: UsageTotals,
    answering_cost_24h: Decimal,
    daily_budget_usd: float,
    retention_days: int,
    questions_deleted: int,
) -> dict[str, Any]:
    """One usage summary, in the form it is stored. ``runs`` are newest first."""
    in_period = [
        run
        for run in runs
        if run.get("finished_at") and start <= datetime.fromisoformat(run["finished_at"]) < now
    ]
    answering = sum(
        (t.cost_usd for t in totals.purposes if t.purpose in BUDGET_PURPOSES), Decimal(0)
    )
    return {
        "record_type": RECORD_TYPE,
        # First, so a stopped refresh is the first thing read (Q5).
        "refresh": refresh_status(runs, now=now),
        "written_at": now.isoformat(),
        "period_start": start.isoformat(),
        "period_end": now.isoformat(),
        "questions": {
            "total": sum(totals.questions.values()),
            "by_outcome": dict(sorted(totals.questions.items())),
        },
        "answering": {
            "cost_usd_in_period": _money(answering),
            "cost_usd_preceding_24_hours": _money(answering_cost_24h),
            "daily_budget_usd": daily_budget_usd,
            "budget_stops": [
                {
                    "first_refusal": stop.first_refusal.isoformat(),
                    "last_refusal": stop.last_refusal.isoformat(),
                    "questions_refused": stop.refused,
                }
                for stop in totals.budget_stops
            ],
        },
        "model_calls": [
            {
                "purpose": t.purpose,
                "counts_toward_budget": t.purpose in BUDGET_PURPOSES,
                "calls": t.calls,
                "input_tokens": t.input_tokens,
                "cached_input_tokens": t.cached_input_tokens,
                "output_tokens": t.output_tokens,
                "cost_usd": _money(t.cost_usd),
                # Calls with no price configured. Their cost is unknown, not zero.
                "unpriced_calls": t.unpriced_calls,
            }
            for t in totals.purposes
        ],
        "index_builder_runs": [
            {
                "finished_at": run["finished_at"],
                "status": run.get("status"),
                "scope": run.get("scope"),
                "mode": run.get("mode") or "",
                "updated": run.get("updated"),
                "unchanged": run.get("unchanged"),
                "removed": run.get("removed", 0),
                "failed": (run.get("failed") or 0) + (run.get("crawl_failed") or 0),
                "ingestion": run.get("ingestion") or {},
            }
            for run in in_period[:MAX_RUNS_LISTED]
        ],
        "index_builder_runs_not_listed": max(0, len(in_period) - MAX_RUNS_LISTED),
        "question_log": {"retention_days": retention_days, "questions_deleted": questions_deleted},
    }


def to_text(summary: Mapping[str, Any]) -> str:
    """The summary as the usage command prints it."""
    questions = summary["questions"]
    answering = summary["answering"]
    lines = [
        f"OWE usage summary: {summary['period_start']} to {summary['period_end']}",
        f"  Refresh:           {summary['refresh']['text']}",
    ]
    outcomes = ", ".join(f"{name} {count}" for name, count in questions["by_outcome"].items())
    lines.append(
        f"  Questions:         {questions['total']}" + (f" ({outcomes})" if outcomes else "")
    )
    lines.append(
        f"  Answering cost:    ${answering['cost_usd_in_period']} in this period; "
        f"${answering['cost_usd_preceding_24_hours']} in the preceding 24 hours, "
        f"against a budget of ${answering['daily_budget_usd']:.2f}"
    )
    stops = answering["budget_stops"]
    if not stops:
        lines.append("  Budget stops:      none")
    for stop in stops:
        lines.append(
            f"  Budget stop:       {stop['questions_refused']} question(s) refused, "
            f"{stop['first_refusal']} to {stop['last_refusal']}"
        )
    lines.append("  Model calls:" + ("" if summary["model_calls"] else "       none"))
    for calls in summary["model_calls"]:
        unpriced = (
            f"; {calls['unpriced_calls']} call(s) have no price configured"
            if calls["unpriced_calls"]
            else ""
        )
        budget = "" if calls["counts_toward_budget"] else " (outside the answering budget)"
        lines.append(
            f"    {calls['purpose'] + ':':<20}{calls['calls']} call(s), "
            f"{calls['input_tokens']:,} input token(s) ({calls['cached_input_tokens']:,} cached), "
            f"{calls['output_tokens']:,} output, ${calls['cost_usd']}{unpriced}{budget}"
        )
    runs = summary["index_builder_runs"]
    lines.append("  Index Builder runs:" + ("" if runs else " none finished in this period"))
    for run in runs:
        if run["status"] == STATUS_SKIPPED:
            lines.append(f"    {run['finished_at']}  skipped: another run was writing the index")
            continue
        cost = (run["ingestion"] or {}).get("cost_usd")
        lines.append(
            f"    {run['finished_at']}  {run['mode'] or run['scope'] or 'run'}  {run['status']}: "
            f"updated {run['updated']}, unchanged {run['unchanged']}, removed {run['removed']}, "
            f"failed {run['failed']}" + (f", embedding ${cost}" if cost is not None else "")
        )
    if summary["index_builder_runs_not_listed"]:
        lines.append(f"    ... and {summary['index_builder_runs_not_listed']} more")
    log = summary["question_log"]
    lines.append(
        f"  Question log:      {log['questions_deleted']} question(s) older than "
        f"{log['retention_days']} days deleted"
    )
    return "\n".join(lines)
