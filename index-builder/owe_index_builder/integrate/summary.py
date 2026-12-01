"""What a run did, and the exit code that follows from it.

Exit codes
----------
0  Every page was indexed or was unchanged.
1  The run failed: bad configuration, no usable input, nothing succeeded, or
   the share of failed pages exceeded ``--max-failure-rate``.
2  Partial: some pages failed, within ``--max-failure-rate``. The index was
   updated for the rest. The failures are listed in the summary.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_PARTIAL = 2

DEFAULT_MAX_FAILURE_RATE = 0.10
MAX_FAILURES_LISTED = 50


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Failure:
    url: str
    stage: str  # fetch | chunk | embed | store
    error: str


@dataclass
class RunSummary:
    source: str  # crawl | seeds
    dry_run: bool = False
    started_at: str = field(default_factory=utc_now)
    finished_at: str = ""
    index_fingerprint: str = ""
    collection: str = ""

    pages_total: int = 0  # pages offered to the run, including ones that failed to load
    updated: int = 0
    unchanged: int = 0
    would_update: int = 0  # dry run only
    failed: int = 0
    empty: int = 0  # pages with no text; not indexed, not counted as failures
    thin_skipped: int = 0

    chunks_written: int = 0
    chunks_deleted: int = 0
    chunks_planned: int = 0  # dry run only

    failures: list[Failure] = field(default_factory=list)
    fatal_error: str = ""
    crawl: dict[str, Any] = field(default_factory=dict)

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
    def failure_rate(self) -> float:
        return self.failed / self.pages_total if self.pages_total else 0.0

    def exit_code(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> int:
        if self.fatal_error or self.pages_total == 0 or self.succeeded == 0:
            return EXIT_FAILED
        if self.failed == 0:
            return EXIT_OK
        if self.failure_rate > max_failure_rate:
            return EXIT_FAILED
        return EXIT_PARTIAL

    def status(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        return {EXIT_OK: "ok", EXIT_PARTIAL: "partial", EXIT_FAILED: "failed"}[
            self.exit_code(max_failure_rate)
        ]

    # -- output ---------------------------------------------------------------
    def to_dict(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> dict[str, Any]:
        data = asdict(self)
        data["failures"] = data["failures"][:MAX_FAILURES_LISTED]
        data["failures_truncated"] = max(0, len(self.failures) - MAX_FAILURES_LISTED)
        data["failure_rate"] = round(self.failure_rate, 4)
        data["max_failure_rate"] = max_failure_rate
        data["status"] = self.status(max_failure_rate)
        data["exit_code"] = self.exit_code(max_failure_rate)
        return data

    def to_text(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        status = self.status(max_failure_rate).upper()
        mode = " (dry run: nothing embedded, nothing written)" if self.dry_run else ""
        lines = [
            f"Index builder run: {status}{mode}",
            f"  Source:            {self.source}",
            f"  Pages offered:     {self.pages_total}",
        ]
        if self.dry_run:
            lines.append(
                f"  Would index:       {self.would_update} page(s), {self.chunks_planned} chunk(s)"
            )
        else:
            lines += [
                f"  Updated:           {self.updated}",
                f"  Unchanged:         {self.unchanged}",
                f"  Chunks written:    {self.chunks_written}",
                f"  Chunks deleted:    {self.chunks_deleted}",
            ]
        lines += [
            f"  Failed:            {self.failed} ({self.failure_rate:.1%}; "
            f"limit {max_failure_rate:.0%})",
            f"  Empty (no text):   {self.empty}",
        ]
        if self.thin_skipped:
            lines.append(f"  Thin (skipped):    {self.thin_skipped}")
        if self.fatal_error:
            lines.append(f"  Fatal error:       {self.fatal_error}")
        for failure in self.failures[:MAX_FAILURES_LISTED]:
            lines.append(f"  FAILED [{failure.stage}] {failure.url}: {failure.error}")
        if len(self.failures) > MAX_FAILURES_LISTED:
            lines.append(f"  ... and {len(self.failures) - MAX_FAILURES_LISTED} more failure(s)")
        return "\n".join(lines)

    def to_markdown(self, max_failure_rate: float = DEFAULT_MAX_FAILURE_RATE) -> str:
        status = self.status(max_failure_rate)
        badge = {"ok": "✅ ok", "partial": "⚠️ partial", "failed": "❌ failed"}[status]
        rows = [
            ("Status", badge + (" (dry run)" if self.dry_run else "")),
            ("Source", self.source),
            ("Pages offered", self.pages_total),
        ]
        if self.dry_run:
            rows.append(
                ("Would index", f"{self.would_update} pages / {self.chunks_planned} chunks")
            )
        else:
            rows += [
                ("Updated", self.updated),
                ("Unchanged (skipped)", self.unchanged),
                ("Chunks written", self.chunks_written),
                ("Chunks deleted", self.chunks_deleted),
            ]
        rows += [
            ("Failed", f"{self.failed} ({self.failure_rate:.1%}, limit {max_failure_rate:.0%})"),
            ("Empty (no text)", self.empty),
        ]
        if self.fatal_error:
            rows.append(("Fatal error", self.fatal_error))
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
