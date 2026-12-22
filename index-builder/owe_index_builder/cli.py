"""Command line for the index builder.

    owe-index-builder crawl                      scrape; write discovered_urls.json
    owe-index-builder integrate --source crawl   integrate the crawler's output
    owe-index-builder integrate --source seeds   integrate the seed list only
    owe-index-builder run                        crawl, then integrate what was crawled
    owe-index-builder run --mode weekly          the weekly crawl: the whole site, and removal
    owe-index-builder run --mode daily           the daily crawl: the pages whose sitemap date changed
    owe-index-builder run --scope URL            crawl and integrate one subtree of the site
    owe-index-builder usage                      write and print the 12-hour usage summary
    owe-index-builder freshness                  exit 1 unless a refresh succeeded recently

``--mode`` needs a deployment configuration file (``OWE_CONFIG``), which
holds the page-selection rules. With no file and no mode, every command
behaves as it did before the rules existed.

Add ``--dry-run`` to ``integrate`` or ``run`` to see what would be indexed
without embedding, writing, or recording hashes. Exit codes are documented in
``owe_index_builder.integrate.summary``: 0 ok, 1 failed, 2 partial.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from owe_index import (
    ConfigError,
    DeploymentConfig,
    Embedder,
    IndexSettings,
    IndexWriter,
    ModelCall,
    PageState,
    UsageReports,
    load_config,
)
from owe_index.usage import PURPOSE_INGESTION
from owe_index_builder import paths
from owe_index_builder import usage as usage_summary
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.pipeline import DEFAULT_WORKERS, integrate
from owe_index_builder.integrate.removal import GONE_STATUS, plan_removals
from owe_index_builder.integrate.summary import (
    DEFAULT_MAX_FAILURE_RATE,
    EXIT_FAILED,
    EXIT_OK,
    MAX_REMOVED_LISTED,
    MODE_DAILY,
    MODE_WEEKLY,
    REFRESH_SCOPES,
    SCOPE_DAILY,
    SCOPE_FULL,
    SCOPE_LIMITED,
    SCOPE_SEEDS,
    STATUS_SKIPPED,
    RunSummary,
    refresh_status,
)

# What "no depth limit" is to the crawler, which compares depths with a number.
NO_DEPTH_LIMIT = 1_000_000

log = logging.getLogger("owe-index-builder")


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def _open_store(settings: IndexSettings) -> IndexWriter:
    return settings.writer()


def _open_embedder(settings: IndexSettings) -> Embedder:
    return settings.embedder()


def _open_usage(settings: IndexSettings) -> UsageReports | None:
    """The usage log, or None on a store that keeps none (Firestore)."""
    return settings.usage_reports()


@dataclass
class _Rules:
    """The page-selection rules a run is under: present only with a configuration file."""

    config: DeploymentConfig
    crawler: Any  # the crawler module, for its URL helpers
    mode: str = ""
    # The indexed pages as they stood before the run, once loaded.
    states: dict[str, PageState] | None = None
    sitemaps: dict[str, Any] = field(default_factory=dict)  # the daily run's choice

    @property
    def crawl_rules(self) -> sources.CrawlRules:
        crawler = self.crawler
        return sources.CrawlRules(
            normalize=crawler.normalize_url,
            in_scope=lambda url: (
                crawler.is_oregonstate_url(url)
                and not crawler.should_skip_url(url)
                and not crawler.is_excluded_url(url)
            ),
        )


def _publish(summary: RunSummary, args: argparse.Namespace) -> None:
    """Print the summary and write it wherever it was asked for."""
    rate = args.max_failure_rate
    print(summary.to_text(rate), flush=True)
    if args.summary_json:
        Path(args.summary_json).write_text(
            json.dumps(summary.to_dict(rate), indent=2), encoding="utf-8"
        )
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary.to_markdown(rate))


@dataclass
class _Index:
    """The opened index a run writes: its settings, embedder, and store."""

    settings: IndexSettings
    embedder: Embedder
    writer: IndexWriter


def _open_index() -> _Index:
    settings = IndexSettings.from_env()
    index = _Index(settings, _open_embedder(settings), _open_store(settings))
    log.info("Index: %s", settings.store)
    return index


def _run_id(summary: RunSummary) -> str:
    return summary.started_at.replace(":", "").replace("+", "Z")[:17] + uuid.uuid4().hex[:6]


def _record(summary: RunSummary, index: _Index, args: argparse.Namespace) -> None:
    """Record the run in the index, so freshness can be checked there.

    A run that cannot be recorded is never a clean success, and a failed run
    stays failed: the summary alone decides the exit code, so what is printed
    and what is returned cannot disagree.
    """
    summary.collection = index.settings.index_name
    if index.settings.config.source is not None:
        summary.settings = index.settings.config.as_record()
        # Each run record opens with whether a refresh has succeeded lately,
        # this run included (Q5).
        try:
            earlier = index.writer.recent_runs()
        except Exception as exc:  # noqa: BLE001 - reported with the record below
            log.warning("Could not read earlier runs: %s", exc)
            earlier = []
        summary.refresh = refresh_status([summary.to_dict(args.max_failure_rate), *earlier])
    try:
        index.writer.record_run(_run_id(summary), summary.to_dict(args.max_failure_rate))
    except Exception as exc:  # noqa: BLE001
        log.error("Could not record the run in the index: %s", exc)
        summary.record_error = str(exc)[:300]


def _claim(index: _Index, source: str, args: argparse.Namespace) -> int | None:
    """Claim the index for this run. Returns an exit code when the run must stop."""
    try:
        claimed = index.writer.begin_run()
    except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
        return _failed(source, False, f"Run aborted: {exc}", args)
    if claimed:
        return None
    summary = RunSummary(source=source, skipped="a run is in progress").finish()
    log.warning("Skipped: another Index Builder run is writing the index.")
    _record(summary, index, args)
    _publish(summary, args)
    return summary.exit_code(args.max_failure_rate)


def _failed(source: str, dry_run: bool, message: str, args: argparse.Namespace) -> int:
    summary = RunSummary(source=source, dry_run=dry_run, fatal_error=message).finish()
    log.error(message)
    _publish(summary, args)
    return EXIT_FAILED


def _apply_page_selection(crawler, args: argparse.Namespace) -> _Rules | None:
    """Give the crawler the configuration file's page-selection rules, and the scope.

    With no configuration file the crawler keeps the limits it read from the
    environment (``CRAWL_MAX_PAGES``, ``CRAWL_MAX_DEPTH``, ``CRAWL_MIN_WORDS``),
    as ``etl.yml`` sets them, and None is returned: the run is under no rules.
    """
    mode = getattr(args, "mode", None) or ""
    prefixes = []
    for prefix in getattr(args, "scope", None) or []:
        normalized = crawler.normalize_url(prefix.strip())
        if urlparse(normalized).scheme != "https" or not crawler.is_oregonstate_url(normalized):
            raise ConfigError(
                f"--scope must be an https address on {crawler.BASE_URL_TO_SCRAPE}: {prefix}"
            )
        prefixes.append(normalized)
    if mode and prefixes:
        raise ConfigError("--mode and --scope cannot be combined: a scoped run has no schedule.")
    crawler.CRAWL_SCOPE_PREFIXES = prefixes
    if prefixes:
        log.info("Crawl scope: %s", ", ".join(prefixes))

    config = load_config()
    if config.source is None:
        if mode:
            raise ConfigError(
                "--mode needs a deployment configuration file: set OWE_CONFIG. The page-selection "
                "rules the daily and weekly crawls follow are read from it."
            )
        return None
    rules = config.page_selection
    crawler.CRAWL_MAX_PAGES = rules.page_cap
    crawler.CRAWL_MAX_DEPTH = NO_DEPTH_LIMIT if rules.max_depth is None else rules.max_depth
    crawler.MIN_TEXT_WORDS = rules.short_page_words
    crawler.CRAWL_FOLLOW_THIN_LINKS = True
    crawler.CRAWL_MODE = mode or None
    log.info(
        "Page selection from %s: page cap %d, %s, pages under %d words followed and not indexed",
        config.source,
        rules.page_cap,
        "no depth limit" if rules.max_depth is None else f"depth limit {rules.max_depth}",
        rules.short_page_words,
    )
    return _Rules(config=config, crawler=crawler, mode=mode)


def cmd_crawl(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

    try:
        _apply_page_selection(crawler, args)
    except ConfigError as exc:
        log.error("%s", exc)
        return EXIT_FAILED
    if args.output:
        crawler.DISCOVERED_URLS_FILE = Path(args.output)
    discovered = crawler.crawl(seed_urls=crawler.CRAWL_SCOPE_PREFIXES or None)
    if not discovered:
        log.error("The crawl captured no pages; failing so the run is not reported as a success.")
        return EXIT_FAILED
    return EXIT_OK


def cmd_integrate(
    args: argparse.Namespace, index: _Index | None = None, rules: _Rules | None = None
) -> int:
    """Integrate pages. ``index`` and ``rules`` are given by ``run``, which claimed
    the index and set the crawler up before crawling."""
    source, dry_run = args.source, args.dry_run

    # Validate the file before loading inputs, including credential-free dry runs.
    # IndexSettings also checks credentials, so it is opened only for a real run.
    try:
        config = load_config()
    except ConfigError as exc:
        return _failed(source, dry_run, str(exc), args)
    if rules is None and source == "crawl" and config.source is not None:
        # A crawl output integrated on its own is read under the same rules.
        from owe_index_builder.scrape import crawler

        rules = _Rules(config=config, crawler=crawler)

    # 1. Load the pages. A dry run of the seed list does not fetch them.
    try:
        if source == "crawl":
            loaded = sources.load_crawl_output(
                Path(args.crawl_output or paths.CRAWL_OUTPUT_FILE),
                # Under the rules a short page is followed and never indexed.
                skip_thin=args.skip_thin or rules is not None,
                rules=rules.crawl_rules if rules else None,
            )
            if rules is not None and not rules.mode:
                rules.mode = loaded.crawl_mode
        elif dry_run:
            urls = sources.read_url_list(Path(args.seeds or paths.SEEDS_FILE))
            print(f"Dry run: would fetch and integrate {len(urls)} seed URL(s):")
            for url in urls:
                print(f"  {url}")
            return EXIT_OK
        else:
            loaded = sources.load_seed_pages(Path(args.seeds or paths.SEEDS_FILE))
    except sources.SourceError as exc:
        return _failed(source, dry_run, str(exc), args)

    # 2. Open the embedder and the store and claim the index, unless this is
    #    a dry run or ``run`` has done so already.
    if dry_run or index is not None:
        return _integrate_loaded(args, loaded, index, rules)
    try:
        index = _open_index()
    except ConfigError as exc:
        return _failed(source, dry_run, str(exc), args)
    except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
        return _failed(source, dry_run, f"Run aborted: {exc}", args)
    stopped = _claim(index, source, args)
    if stopped is not None:
        return stopped
    try:
        return _integrate_loaded(args, loaded, index, rules)
    finally:
        index.writer.end_run()


def _scope(args: argparse.Namespace, loaded: sources.LoadedPages, rules: _Rules | None) -> str:
    """How much of the site this run could have refreshed."""
    if args.source == "seeds":
        return SCOPE_SEEDS
    if rules is None:
        # No configuration file: a crawl at the full limits is a full refresh, as before.
        return SCOPE_LIMITED if args.limited or not loaded.crawl_was_full else SCOPE_FULL
    covered = loaded.crawl_completed and not loaded.page_cap_hit and not loaded.scope_prefixes
    if args.limited or not covered:
        return SCOPE_LIMITED
    return SCOPE_DAILY if rules.mode == MODE_DAILY else SCOPE_FULL


def _remove_pages(
    summary: RunSummary,
    loaded: sources.LoadedPages,
    states: dict[str, PageState],
    index: _Index,
    rules: _Rules,
    args: argparse.Namespace,
) -> None:
    """Take out of the index the pages the crawl found gone (Q12)."""
    # A 404 or 410 is the site's answer about a page. Any other failure may be
    # the crawl's own trouble, and a crawl that lost this much of what it tried
    # to a firewall block or an outage must not be read as pages having gone.
    unanswered = sum(
        1 for failure in loaded.crawl_failures.values() if failure["status_code"] not in GONE_STATUS
    )
    tried = len(loaded.reached) + len(loaded.crawl_failures)
    lost = unanswered / tried if tried else 0.0
    if lost > args.max_failure_rate:
        summary.removal_withheld = (
            f"{lost:.0%} of the pages the crawl tried failed with an error other than "
            "404 or 410, so nothing was removed and no page was counted as missed"
        )
        return
    weekly = rules.mode == MODE_WEEKLY
    sweep = weekly and summary.scope == SCOPE_FULL
    if weekly and not sweep:
        summary.removal_withheld = (
            "the crawl did not cover the whole site, so no page was counted as missed"
        )
    plan = plan_removals(
        states,
        loaded,
        sweep=sweep,
        crawls_before_removal=rules.config.page_selection.weekly_crawls_before_removal,
        blocked_domains=loaded.crawl_domains_blocked,
    )
    for url, reason in plan.remove.items():
        try:
            index.writer.remove_page(url)
        except Exception as exc:  # noqa: BLE001 - reported per page, like any other failure
            summary.add_failure(url, "remove", str(exc))
            continue
        summary.removed += 1
        if len(summary.removed_pages) < MAX_REMOVED_LISTED:
            summary.removed_pages.append({"url": url, "reason": reason})
        log.info("Removed from the index (%s): %s", reason, url)
    try:
        index.writer.set_missed_sweeps(plan.missed)
    except Exception as exc:  # noqa: BLE001
        summary.add_failure("(missed-crawl counts)", "remove", str(exc))
    summary.missed_once = sum(1 for count in plan.missed.values() if count)


def _check_coverage(summary: RunSummary, loaded: sources.LoadedPages, rules: _Rules) -> None:
    """Compare the weekly crawl with the sitemaps, for the run record only."""
    from owe_index_builder.scrape import sitemaps

    crawler = rules.crawler
    try:
        found = sitemaps.read_sitemaps(
            {urlparse(url).hostname or "" for url in loaded.reached} - {""},
            fetch=sitemaps.site_fetcher(crawler),
            normalize=crawler.normalize_url,
            on_site=crawler.is_oregonstate_url,
            in_scope=rules.crawl_rules.in_scope,
        )
        summary.sitemaps = sitemaps.coverage(loaded.reached, found, normalize=crawler.normalize_url)
    except Exception as exc:  # noqa: BLE001 - a check, never a reason to fail the refresh
        log.warning("Sitemap coverage check failed: %s", exc)
        summary.sitemaps = {"error": str(exc)[:300]}


def _log_ingestion(summary: RunSummary, index: _Index) -> None:
    """Write the run's embedding calls to the usage log, under the purpose ``ingestion``.

    They are outside the answering budget. A store with no usage log
    (Firestore) records nothing here, as before.
    """
    if not summary.embedded_tokens:
        return
    try:
        reports = _open_usage(index.settings)
        if reports is None:
            return
        price = index.settings.config.embedding.usd_per_million
        cost = (
            None
            if price is None
            else Decimal(summary.embedded_tokens) * Decimal(str(price)) / Decimal(1_000_000)
        )
        summary.ingestion = {
            "embedded_tokens_estimate": summary.embedded_tokens,
            # None: no price is configured for the embedding Model. Never zero.
            "cost_usd": None if cost is None else f"{cost:.6f}",
        }
        try:
            reports.record_calls(
                [
                    ModelCall(
                        purpose=PURPOSE_INGESTION,
                        provider=index.settings.config.embedding.provider,
                        model=index.embedder.model,
                        input_tokens=summary.embedded_tokens,
                        cost_usd=cost,
                        estimated=True,
                    )
                ]
            )
        finally:
            close = getattr(reports, "close", None)
            if close:
                close()
    except Exception as exc:  # noqa: BLE001
        log.error("Could not write the run's Model calls to the usage log: %s", exc)
        summary.usage_error = str(exc)[:300]


def _integrate_loaded(
    args: argparse.Namespace,
    loaded: sources.LoadedPages,
    index: _Index | None,
    rules: _Rules | None = None,
) -> int:
    source, dry_run = args.source, args.dry_run
    embedder = index.embedder if index else None
    writer = index.writer if index else None

    # 3. Integrate. Pages the crawl lost count against the run, and only a
    #    crawl that covered the site can make this a refresh.
    scope = _scope(args, loaded, rules)
    removing = rules is not None and index is not None and source == "crawl"
    try:
        # The index as it stood before this run decides what the run removes.
        states = None
        if removing:
            states = rules.states if rules.states is not None else writer.load_page_states()
        summary = integrate(
            loaded.pages,
            source=source,
            embedder=embedder,
            writer=writer,
            dry_run=dry_run,
            workers=args.workers,
            input_failures=loaded.failures,
            empty=loaded.empty,
            thin_skipped=loaded.thin_skipped,
            scope=scope,
            crawl_failed=loaded.crawl_failed,
            crawl_domains_blocked=loaded.crawl_domains_blocked,
            crawl_interrupted=source == "crawl" and not loaded.crawl_completed,
            mode=rules.mode if rules else "",
        )
    except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
        return _failed(source, dry_run, f"Run aborted: {exc}", args)

    summary.crawl = loaded.crawl_summary
    if rules is not None and source == "crawl":
        if loaded.page_cap_hit:
            summary.page_cap_hit = rules.config.page_selection.page_cap
        summary.sitemaps = dict(rules.sitemaps)
        if removing:
            _remove_pages(summary, loaded, states, index, rules, args)
        if (
            removing
            and summary.scope == SCOPE_FULL
            and rules.mode == MODE_WEEKLY
            and rules.config.page_selection.sitemaps_check_coverage
        ):
            _check_coverage(summary, loaded, rules)

    # 4. Record the run's Model calls in the usage log, and the run in the index.
    if index is not None:
        _log_ingestion(summary, index)
        _record(summary, index, args)

    _publish(summary, args)
    return summary.exit_code(args.max_failure_rate)


def _last_refresh_started(runs: list[dict]) -> datetime | None:
    """When the most recent successful refresh began: what a daily run compares dates with."""
    for run in runs:
        if (
            run.get("scope") in REFRESH_SCOPES
            and run.get("status") in ("ok", "partial")
            and not run.get("dry_run")
            and run.get("started_at")
        ):
            return datetime.fromisoformat(run["started_at"])
    return None


def _choose_daily_pages(index: _Index, rules: _Rules) -> list[str]:
    """The indexed pages whose sitemap date changed since the last refresh began."""
    from owe_index_builder.scrape import sitemaps

    crawler = rules.crawler
    since = _last_refresh_started(index.writer.recent_runs())
    if since is None:
        raise ConfigError(
            "A daily run refreshes the pages whose sitemap date changed since the last refresh, "
            "and no successful refresh is on record. Run `--mode weekly` first."
        )
    states = rules.states or {}
    found = sitemaps.read_sitemaps(
        {urlparse(url).hostname or "" for url in states} - {""},
        fetch=sitemaps.site_fetcher(crawler),
        normalize=crawler.normalize_url,
        on_site=crawler.is_oregonstate_url,
        in_scope=rules.crawl_rules.in_scope,
    )
    chosen = sitemaps.changed_pages(states, found, since, normalize=crawler.normalize_url)
    listed = sum(1 for url in states if crawler.normalize_url(url) in found.entries)
    rules.sitemaps = {
        **found.as_record(),
        "since": since.isoformat(),
        "indexed_pages": len(states),
        "indexed_pages_listed": listed,
        # A page no sitemap lists is refreshed by the weekly crawl only.
        "indexed_pages_not_listed": len(states) - listed,
        "pages_chosen": len(chosen),
    }
    log.info(
        "Daily run: %d of %d indexed page(s) changed since %s, by the sitemaps of %d host(s)",
        len(chosen), len(states), since.isoformat(), found.hosts_checked,
    )  # fmt: skip
    return chosen


def cmd_run(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

    try:
        rules = _apply_page_selection(crawler, args)
        if args.dry_run and args.mode == MODE_DAILY:
            raise ConfigError(
                "A daily run chooses its pages from the index, which a dry run does not open."
            )
    except ConfigError as exc:
        return _failed("crawl", args.dry_run, str(exc), args)
    # Claim the index before the crawl, so a run that would be skipped
    # requests no pages. A dry run writes nothing and claims nothing.
    index: _Index | None = None
    if not args.dry_run:
        try:
            index = _open_index()
        except ConfigError as exc:
            return _failed("crawl", args.dry_run, str(exc), args)
        except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
            return _failed("crawl", args.dry_run, f"Run aborted: {exc}", args)
        stopped = _claim(index, "crawl", args)
        if stopped is not None:
            return stopped
    try:
        seeds: list[str] | None = crawler.CRAWL_SCOPE_PREFIXES or None
        known: set[str] | None = None
        args.source = "crawl"
        if rules is not None and index is not None:
            try:
                rules.states = index.writer.load_page_states()
                daily = rules.mode == MODE_DAILY
                if daily and rules.config.page_selection.sitemaps_choose_daily_pages:
                    seeds = _choose_daily_pages(index, rules)
                    known = set(rules.states)
            except ConfigError as exc:
                return _failed("crawl", args.dry_run, str(exc), args)
            except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
                return _failed("crawl", args.dry_run, f"Run aborted: {exc}", args)
            if seeds is not None and not seeds:
                # Nothing changed, so nothing is requested from the site.
                log.info("Daily run: no indexed page's sitemap date changed; nothing to crawl.")
                unchanged = sources.LoadedPages(
                    crawl_metadata={"completed": True, "config": {"mode": MODE_DAILY}}
                )
                return _integrate_loaded(args, unchanged, index, rules)
        controller = crawler.CrawlController()
        discovered = crawler.crawl(seed_urls=seeds, controller=controller, known_urls=known)
        if controller.stop_requested.is_set() and not controller.embed_requested.is_set():
            log.info("Crawl stopped by operator; skipping integration.")
            return EXIT_OK
        if not discovered and rules is None:
            log.error("The crawl captured no pages; nothing to integrate.")
            return EXIT_FAILED
        args.crawl_output = str(crawler.DISCOVERED_URLS_FILE)
        # A crawl the operator cut short with "embed" did not cover the site. The
        # crawler has recorded that in its output, which is what decides the scope.
        return cmd_integrate(args, index, rules)
    finally:
        if index is not None:
            index.writer.end_run()


def cmd_usage(args: argparse.Namespace) -> int:
    """Write one usage summary to the store and print it. Run every 12 hours.

    The summary covers the time since the previous one. It opens with whether
    a refresh has succeeded in the last 36 hours. Questions older than the
    configured retention are deleted, after the period has been summarized.
    """
    try:
        settings = IndexSettings.from_env(require_api_key=False)
        reports = _open_usage(settings)
        if reports is None:
            print(
                "USAGE NOT WRITTEN: the Firestore store keeps no usage log. "
                'Choose the PostgreSQL store: [store] kind = "postgres".'
            )
            return EXIT_FAILED
        writer = _open_store(settings)  # also creates the schema in a new database
        now = datetime.now(UTC)
        start = usage_summary.period_start(reports.recent_summaries(1), now)
        summary = usage_summary.build_summary(
            now=now,
            start=start,
            runs=writer.recent_runs(),
            totals=reports.usage_between(start, now),
            answering_cost_24h=reports.answering_cost_since(now - usage_summary.BUDGET_WINDOW),
            daily_budget_usd=settings.config.answering.daily_budget_usd,
            retention_days=settings.config.question_log.retention_days,
            questions_deleted=reports.delete_older_than(
                settings.config.question_log.retention_days
            ),
        )
        reports.write_summary(summary, period_start=start, period_end=now, written_at=now)
    except Exception as exc:  # noqa: BLE001 - an unwritten summary is itself the news
        print(f"USAGE NOT WRITTEN: {exc}")
        return EXIT_FAILED
    print(usage_summary.to_text(summary), flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return EXIT_OK


def _age_hours(run: dict) -> float:
    finished = datetime.fromisoformat(run["finished_at"])
    return (datetime.now(UTC) - finished).total_seconds() / 3600


def _describe(run: dict) -> str:
    return (
        f"finished {_age_hours(run):.1f}h ago ({run['finished_at']}), "
        f"status {run.get('status', 'unknown')}, scope {run.get('scope') or 'unknown'}, "
        f"updated {run.get('updated')}, unchanged {run.get('unchanged')}, "
        f"failed {run.get('failed')}, failed in crawl {run.get('crawl_failed')}"
    )


def cmd_freshness(args: argparse.Namespace) -> int:
    """Check two separate things, and exit 1 if either is not met.

    Job activity: the index builder ran recently and did not fail.
    Knowledge freshness: a refresh succeeded recently: a *full* one (the whole
    crawl), or a daily run under a configuration file. A run that refreshed
    only the seed list, or a limited trial, proves the job is alive but says
    nothing about the index's content.
    """
    try:
        writer = _open_store(IndexSettings.from_env(require_api_key=False))
        # A skipped run did nothing, so it says nothing about the job or the index.
        runs = [
            r
            for r in writer.recent_runs()
            if r.get("finished_at") and r.get("status") != STATUS_SKIPPED
        ]
    except Exception as exc:  # noqa: BLE001 - an unreadable store is itself an alarm
        print(f"STALE: could not read run records: {exc}")
        return EXIT_FAILED

    if not runs:
        print("STALE: the index holds no record of a finished index-builder run.")
        return EXIT_FAILED

    acceptable = {"ok"} if args.strict else {"ok", "partial"}
    healthy = True

    latest = runs[0]
    if _age_hours(latest) > args.max_age_hours:
        healthy = False
        print(f"JOB STALE: last run {_describe(latest)}; limit is {args.max_age_hours}h.")
    elif latest.get("status") not in acceptable:
        healthy = False
        print(f"JOB UNHEALTHY: last run {_describe(latest)}.")
    else:
        print(f"JOB OK: last run {_describe(latest)}.")

    full = next(
        (
            r
            for r in runs
            if r.get("status") in acceptable
            and (
                # A daily run refreshes the pages that changed, however few.
                r.get("scope") == SCOPE_DAILY
                or (
                    r.get("scope") == SCOPE_FULL
                    and (r.get("updated") or 0) + (r.get("unchanged") or 0) >= args.min_pages
                )
            )
        ),
        None,
    )
    if full is None:
        healthy = False
        print(
            f"KNOWLEDGE STALE: none of the last {len(runs)} run(s) was a successful full "
            f"refresh of at least {args.min_pages} page(s). Seed-only and limited runs "
            "do not refresh the index."
        )
    elif _age_hours(full) > args.max_age_hours:
        healthy = False
        print(
            f"KNOWLEDGE STALE: last full refresh {_describe(full)}; limit is {args.max_age_hours}h."
        )
    else:
        print(f"KNOWLEDGE FRESH: last full refresh {_describe(full)}.")

    return EXIT_OK if healthy else EXIT_FAILED


def _add_integrate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be indexed. Embeds nothing, writes nothing, records no hashes.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.environ.get("ETL_MAX_WORKERS", DEFAULT_WORKERS)),
        help="Pages processed in parallel (default: ETL_MAX_WORKERS or %(default)s).",
    )
    parser.add_argument(
        "--max-failure-rate",
        type=float,
        default=DEFAULT_MAX_FAILURE_RATE,
        help="Share of pages allowed to fail before the run exits 1 (default: %(default)s).",
    )
    parser.add_argument("--summary-json", help="Also write the run summary to this file.")
    parser.add_argument(
        "--skip-thin",
        action="store_true",
        help="Do not index pages the crawler marked thin (few words).",
    )
    parser.add_argument(
        "--limited",
        action="store_true",
        help="Record this run as a limited trial, not a full refresh. A run is limited "
        "anyway when the crawl was interrupted or ran below the full page or depth limits.",
    )


def _add_scope_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scope",
        action="append",
        metavar="URL",
        help="Keep the crawl to this address and everything beneath it, starting there "
        "instead of at the seed list, e.g. https://advantage.oregonstate.edu/ip-licensing. "
        "May be given more than once. A scoped run is recorded as limited, not as a refresh.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="owe-index-builder", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    crawl = commands.add_parser("crawl", help="Scrape oregonstate.edu from the seed list.")
    crawl.add_argument("--output", help="Where to write the crawl output (JSON).")
    _add_scope_option(crawl)
    crawl.set_defaults(func=cmd_crawl)

    integ = commands.add_parser("integrate", help="Integrate pages into the index.")
    integ.add_argument(
        "--source",
        choices=("crawl", "seeds"),
        required=True,
        help="crawl: the crawler's output file. seeds: fetch only the seed URLs.",
    )
    integ.add_argument(
        "--crawl-output", help="Crawler output file (default: discovered_urls.json)."
    )
    integ.add_argument("--seeds", help="Seed list (default: index-builder/seeds.txt).")
    _add_integrate_options(integ)
    integ.set_defaults(func=cmd_integrate)

    fresh = commands.add_parser(
        "freshness",
        help="Check that the job ran recently AND that a full refresh succeeded recently "
        "(exit 1 if not). Read-only.",
    )
    fresh.add_argument("--max-age-hours", type=float, default=36.0)
    fresh.add_argument(
        "--min-pages",
        type=int,
        default=100,
        help="Pages a run must have indexed or found unchanged to count as a full refresh "
        "(default: %(default)s).",
    )
    fresh.add_argument("--strict", action="store_true", help="Treat a partial run as unhealthy.")
    fresh.set_defaults(func=cmd_freshness)

    run = commands.add_parser("run", help="Crawl, then integrate what was crawled.")
    run.add_argument(
        "--mode",
        choices=(MODE_DAILY, MODE_WEEKLY),
        help="daily: refresh the indexed pages whose sitemap date changed, and the new pages "
        "they link to. weekly: crawl the whole site from the seed list and remove the pages "
        "found gone. The host's timer passes the mode. Needs OWE_CONFIG. Without --mode the "
        "run crawls the whole site and removes nothing it did not fetch.",
    )
    _add_scope_option(run)
    _add_integrate_options(run)
    run.set_defaults(func=cmd_run, seeds=None, crawl_output=None)

    usage = commands.add_parser(
        "usage",
        help="Write the usage summary to the store and print it (run every 12 hours). "
        "Deletes questions older than the configured retention. PostgreSQL store only.",
    )
    usage.add_argument("--json", help="Also write the summary to this file.")
    usage.set_defaults(func=cmd_usage)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_logging()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
