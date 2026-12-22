"""What a run did, and the exit code that follows from it.

Exit codes
----------
0  Every page was crawled and indexed (or was unchanged), and the run was
   recorded.
1  The run failed: bad configuration, no usable input, nothing succeeded, or
   the share of failed pages exceeded ``--max-failure-rate``.
2  Partial: something went wrong, within ``--max-failure-rate``. The index was
   updated for the rest. What went wrong is listed in the summary.

A page counts as failed whether it failed in the crawl (it could not be
fetched) or in integration (it could not be chunked, embedded, or stored).
The failure rate is taken over every page the run attempted, so a crawl that
lost most of the site cannot be reported as a success by the step after it.

A run's ``scope`` says how much of the site it could have refreshed:

full     the crawler's output from a crawl at full limits; under a
         configuration file, a crawl of the whole site that ran to its own
         end without reaching the page cap
daily    a daily run: the indexed pages whose sitemap date changed, and the
         new pages they link to
limited  the crawler's output from a reduced crawl: a trial at lower limits,
         or a crawl that was interrupted. The crawler records in its output
         whether it ran to its own end, so this holds however and whenever
         that output is integrated.
seeds    the seed list only

A full or a daily run that succeeds is a refresh. Every run record, and
every usage summary, opens with whether one succeeded in the last 36 hours
(Q5), because the administrators learn of a stopped refresh from those.

Under a configuration file the page cap is a safety stop: a crawl that
reaches it with pages still queued is recorded as failed, whatever else it
did. A daily run on a day nothing changed offers no pages and is ok.

A run that finds another run writing the index does nothing and is recorded
as ``skipped``. It exits 0: the run in progress is doing the work, and a
freshness check passes over skipped runs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_PARTIAL = 2

SCOPE_FULL = "full"
SCOPE_LIMITED = "limited"
SCOPE_SEEDS = "seeds"
SCOPE_DAILY = "daily"

MODE_DAILY = "daily"
MODE_WEEKLY = "weekly"

# The scopes that refresh the index, and how recent a refresh must be (Q5).
REFRESH_SCOPES = (SCOPE_FULL, SCOPE_DAILY)
REFRESH_MAX_AGE_HOURS = 36.0
MAX_REMOVED_LISTED = 50

STATUS_SKIPPED = "skipped"

DEFAULT_MAX_FAILURE_RATE = 0.10
MAX_FAILURES_LISTED = 50


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def refresh_status(
    runs: Iterable[Mapping[str, Any]],
    *,
    now: datetime | None = None,
    max_age_hours: float = REFRESH_MAX_AGE_HOURS,
) -> dict[str, Any]:
    """Whether a refresh succeeded recently, from run records given newest first.

    A refresh is a full or daily run that ended ok or partial. Seed-only,
    limited, skipped, failed, and dry runs refresh nothing.
    """
    now = now or datetime.now(UTC)
    last = next(
        (
            run
            for run in runs
            if run.get("finished_at")
            and run.get("scope") in REFRESH_SCOPES
            and run.get("status") in ("ok", "partial")
            and not run.get("dry_run")
        ),
        None,
    )
    if last is None:
        return {
            "ok": False,
            "text": f"STALE: no refresh has succeeded in the last {max_age_hours:.0f} hours "
            "(no successful refresh is on record)",
        }
    age = (now - datetime.fromisoformat(last["finished_at"])).total_seconds() / 3600
    described = (
        f"the last one, {last.get('scope')} and {last.get('status')}, finished "
        f"{age:.1f} hours ago ({last['finished_at']})"
    )
    ok = age <= max_age_hours
    return {
        "ok": ok,
        "text": (
            f"OK: a refresh succeeded in the last {max_age_hours:.0f} hours; {described}"
            if ok
            else f"STALE: no refresh has succeeded in the last {max_age_hours:.0f} hours; "
            f"{described}"
        ),
        "last_refresh_finished_at": last["finished_at"],
        "last_refresh_scope": last.get("scope"),
        "age_hours": round(age, 2),
    }


@dataclass
class Failure:
    url: str
    stage: str  # fetch | chunk | embed | store
    error: str


@dataclass
class RunSummary:
    source: str  # crawl | seeds
    scope: str = ""  # full | daily | limited | seeds
    mode: str = ""  # daily | weekly, or empty for a run given no mode
    dry_run: bool = False
    started_at: str = field(default_factory=utc_now)
    finished_at: str = ""
    index_fingerprint: str = ""
    collection: str = ""
    # The configuration file's settings this run ran under; empty with no file.
    settings: dict[str, Any] = field(default_factory=dict)
    skipped: str = ""  # why the run did nothing, e.g. "a run is in progress"
    # Whether a refresh has succeeded in the last 36 hours, this run included (Q5).
    refresh: dict[str, Any] = field(default_factory=dict)

    pages_total: int = 0  # pages offered to integration, including ones that failed to load
    updated: int = 0
    unchanged: int = 0
    would_update: int = 0  # dry run only
    failed: int = 0  # failed in integration
    empty: int = 0  # pages with no text; not indexed, not counted as failures
    thin_skipped: int = 0

    chunks_written: int = 0
    chunks_deleted: int = 0
    chunks_planned: int = 0  # dry run only

    # What the crawl lost before integration saw anything.
    crawl_failed: int = 0  # pages the crawler could not fetch
    crawl_interrupted: bool = False  # the crawl did not run to its own end
    crawl_domains_blocked: list[str] = field(default_factory=list)  # circuit breaker tripped

    # The page cap, when the crawl reached it with pages still queued; else 0.
    page_cap_hit: int = 0

    # Pages that left the index (Q12), and pages a weekly crawl missed once.
    removed: int = 0
    removed_pages: list[dict[str, str]] = field(default_factory=list)  # url, reason
    missed_once: int = 0  # counted, not yet removed
    removal_withheld: str = ""  # why this run removed nothing it did not fetch
    # What the sitemaps said: the daily run's choice, or the weekly coverage check.
    sitemaps: dict[str, Any] = field(default_factory=dict)
    # The embedding calls this run made, for the usage log (purpose "ingestion").
    embedded_tokens: int = 0  # estimated
    ingestion: dict[str, Any] = field(default_factory=dict)
    usage_error: str = ""  # the run's Model calls could not be written to the usage log

    failures: list[Failure] = field(default_factory=list)
    fatal_error: str = ""
    record_error: str = ""  # the run could not be recorded in the index
    crawl: dict[str, Any] = field(default_factory=dict)  # the crawler's own summary

    # -- recording ------------------------------------------------------------
    def add_failure(self, url: str, stage: str, error: str) -> None:
        self.failed += 1
        self.failures.append(Failure(url=url, stage=stage, error=error[:500]))

    def finish(self) -> RunSummary:
        self.finished_at = utc_now()
        return self

    # -- outcome --------------------------------------------------------------
    @property
    def succeeded(self) -> int:
        return self.updated + self.unchanged + self.would_update

    @property
    def total_failed(self) -> int:
        return self.failed + self.crawl_failed

    @property
    def attempted(self) -> int:
        return self.pages_total + self.crawl_failed

    @property
    def failure_rate(self) -> float:
        return self.total_failed / self.attempted if self.attempted else 0.0

    def problems(self) -> list[str]:
        """Everything that keeps this run from being a clean success."""
        found = []
        if self.fatal_error:
            found.append(self.fatal_error)
        if self.page_cap_hit:
            found.append(
                f"the crawl reached the page cap of {self.page_cap_hit} with pages still "
                "queued, so it did not cover the site"
            )
        if self.crawl_failed:
            found.append(f"the crawl could not fetch {self.crawl_failed} page(s)")
        if self.crawl_domains_blocked:
            found.append(
                "the crawl gave up on "
                f"{len(self.crawl_domains_blocked)} domain(s) after repeated errors: "
                + ", ".join(self.crawl_domains_blocked[:10])
            )
        if self.failed:
            found.append(f"{self.failed} page(s) failed in integration")
        if self.record_error:
            found.append(f"the run could not be recorded in the index: {self.record_error}")
        if self.usage_error:
            found.append(
                f"the run's Model calls are missing from the usage log: {self.usage_error}"
            )
        return found

    def exit_code(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> int:
        if self.skipped:
            return EXIT_OK
        if self.fatal_error or self.page_cap_hit:
            return EXIT_FAILED
        # A daily run on a day nothing changed has nothing to do, and that is ok.
        nothing_due = self.mode == MODE_DAILY and self.attempted == 0
        if not nothing_due and (self.pages_total == 0 or self.succeeded == 0):
            return EXIT_FAILED
        if self.failure_rate > max_failure_rate:
            return EXIT_FAILED
        return EXIT_PARTIAL if self.problems() else EXIT_OK

    def status(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        if self.skipped:
            return STATUS_SKIPPED
        return {EXIT_OK: "ok", EXIT_PARTIAL: "partial", EXIT_FAILED: "failed"}[
            self.exit_code(max_failure_rate)
        ]

    # -- output ---------------------------------------------------------------
    def to_dict(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> dict[str, Any]:
        data = {"refresh": self.refresh, **asdict(self)}
        data["removed_pages"] = data["removed_pages"][:MAX_REMOVED_LISTED]
        data["failures"] = data["failures"][:MAX_FAILURES_LISTED]
        data["failures_truncated"] = max(0, len(self.failures) - MAX_FAILURES_LISTED)
        data["failure_rate"] = round(self.failure_rate, 4)
        data["max_failure_rate"] = max_failure_rate
        data["problems"] = self.problems()
        data["status"] = self.status(max_failure_rate)
        data["exit_code"] = self.exit_code(max_failure_rate)
        return data

    def _rows(self, max_failure_rate: float) -> list[tuple[str, str]]:
        if self.skipped:
            return [("Skipped", self.skipped)]
        rows = []
        if self.refresh:
            rows.append(("Refresh", self.refresh.get("text", "")))
        rows += [
            (
                "Source",
                f"{self.source} (scope: {self.scope or 'unknown'}"
                + (f", mode: {self.mode})" if self.mode else ")"),
            ),
            ("Pages offered", str(self.pages_total)),
        ]
        if self.dry_run:
            rows.append(
                ("Would index", f"{self.would_update} page(s), {self.chunks_planned} chunk(s)")
            )
        else:
            rows += [
                ("Updated", str(self.updated)),
                ("Unchanged", str(self.unchanged)),
                ("Chunks written", str(self.chunks_written)),
                ("Chunks deleted", str(self.chunks_deleted)),
            ]
        if self.source == "crawl":
            if self.crawl_interrupted:
                rows.append(("Crawl", "interrupted before it finished; not a full refresh"))
            rows.append(("Failed in crawl", str(self.crawl_failed)))
            if self.crawl_domains_blocked:
                rows.append(("Domains given up", ", ".join(self.crawl_domains_blocked[:10])))
            if self.page_cap_hit:
                rows.append(("Page cap reached", f"{self.page_cap_hit}; the run is failed"))
        if self.removed or self.missed_once or self.removal_withheld:
            rows.append(("Removed", f"{self.removed} page(s) left the index"))
            rows.append(("Missed once", f"{self.missed_once} page(s), removed if missed again"))
        if self.removal_withheld:
            rows.append(("Removal withheld", self.removal_withheld))
        if "pages_chosen" in self.sitemaps:
            rows.append(
                (
                    "Sitemaps",
                    f"{self.sitemaps['pages_chosen']} indexed page(s) changed since "
                    f"{self.sitemaps.get('since', 'the last refresh')}",
                )
            )
        if "listed_not_reached" in self.sitemaps:
            rows.append(
                (
                    "Sitemap coverage",
                    f"{self.sitemaps.get('listed_and_reached', 0)} listed and reached, "
                    f"{self.sitemaps['listed_not_reached']} listed but no link reaches them, "
                    f"{self.sitemaps.get('reached_not_listed', 0)} reached but not listed",
                )
            )
        if self.ingestion:
            cost = self.ingestion.get("cost_usd")
            rows.append(
                (
                    "Embedding",
                    f"about {self.embedded_tokens:,} token(s), "
                    + (f"${cost}" if cost is not None else "no price configured"),
                )
            )
        rows += [
            ("Failed in integrate", str(self.failed)),
            (
                "Failure rate",
                f"{self.failure_rate:.1%} of {self.attempted} attempted "
                f"(limit {max_failure_rate:.0%})",
            ),
            ("Empty (no text)", str(self.empty)),
        ]
        if self.thin_skipped:
            rows.append(("Thin (skipped)", str(self.thin_skipped)))
        if self.record_error:
            rows.append(("Run not recorded", self.record_error))
        if self.usage_error:
            rows.append(("Usage not logged", self.usage_error))
        if self.fatal_error:
            rows.append(("Fatal error", self.fatal_error))
        return rows

    def to_text(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        status = self.status(max_failure_rate).upper()
        mode = " (dry run: nothing embedded, nothing written)" if self.dry_run else ""
        lines = [f"Index builder run: {status}{mode}"]
        lines += [f"  {name + ':':<21}{value}" for name, value in self._rows(max_failure_rate)]
        for failure in self.failures[:MAX_FAILURES_LISTED]:
            lines.append(f"  FAILED [{failure.stage}] {failure.url}: {failure.error}")
        if len(self.failures) > MAX_FAILURES_LISTED:
            lines.append(f"  ... and {len(self.failures) - MAX_FAILURES_LISTED} more failure(s)")
        return "\n".join(lines)

    def to_markdown(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        status = self.status(max_failure_rate)
        badge = {
            "ok": "✅ ok",
            "partial": "⚠️ partial",
            "failed": "❌ failed",
            "skipped": "⏭️ skipped",
        }[status]
        rows = [("Status", badge + (" (dry run)" if self.dry_run else ""))]
        rows += self._rows(max_failure_rate)
        out = ["## Index builder run", "", "| | |", "|---|---|"]
        out += [f"| {name} | {value} |" for name, value in rows]
        if self.failures:
            out += ["", "### Failures", "", "| Stage | URL | Error |", "|---|---|---|"]
            for failure in self.failures[:MAX_FAILURES_LISTED]:
                error = failure.error.replace("|", "\\|").replace("\n", " ")
                out.append(f"| {failure.stage} | {failure.url} | {error} |")
            if len(self.failures) > MAX_FAILURES_LISTED:
                out.append(f"\n…and {len(self.failures) - MAX_FAILURES_LISTED} more.")
        return "\n".join(out) + "\n"
