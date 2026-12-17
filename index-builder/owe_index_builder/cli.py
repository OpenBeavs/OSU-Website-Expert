"""Command line for the index builder.

    owe-index-builder crawl                      scrape; write discovered_urls.json
    owe-index-builder integrate --source crawl   integrate the crawler's output
    owe-index-builder integrate --source seeds   integrate the seed list only
    owe-index-builder run                        crawl, then integrate what was crawled
    owe-index-builder freshness                  exit 1 unless a full refresh succeeded recently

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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from owe_index import ConfigError, Embedder, IndexSettings, IndexWriter, load_config
from owe_index_builder import paths
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.pipeline import DEFAULT_WORKERS, integrate
from owe_index_builder.integrate.summary import (
    DEFAULT_MAX_FAILURE_RATE,
    EXIT_FAILED,
    EXIT_OK,
    SCOPE_FULL,
    SCOPE_LIMITED,
    SCOPE_SEEDS,
    STATUS_SKIPPED,
    RunSummary,
)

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


def _apply_page_selection(crawler) -> None:
    """Give the crawler the configuration file's page cap.

    With no configuration file the crawler keeps the limits it read from the
    environment (``CRAWL_MAX_PAGES``), as ``etl.yml`` sets them. The other
    page-selection settings reach the crawler with the rules that use them.
    """
    config = load_config()
    if config.source is not None:
        crawler.CRAWL_MAX_PAGES = config.page_selection.page_cap
        log.info("Page cap %d, from %s", crawler.CRAWL_MAX_PAGES, config.source)


def cmd_crawl(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

    try:
        _apply_page_selection(crawler)
    except ConfigError as exc:
        log.error("%s", exc)
        return EXIT_FAILED
    if args.output:
        crawler.DISCOVERED_URLS_FILE = Path(args.output)
    discovered = crawler.crawl()
    if not discovered:
        log.error("The crawl captured no pages; failing so the run is not reported as a success.")
        return EXIT_FAILED
    return EXIT_OK


def cmd_integrate(args: argparse.Namespace, index: _Index | None = None) -> int:
    """Integrate pages. ``index`` is given by ``run``, which claimed it before crawling."""
    source, dry_run = args.source, args.dry_run

    # Validate the file before loading inputs, including credential-free dry runs.
    # IndexSettings also checks credentials, so it is opened only for a real run.
    try:
        load_config()
    except ConfigError as exc:
        return _failed(source, dry_run, str(exc), args)

    # 1. Load the pages. A dry run of the seed list does not fetch them.
    try:
        if source == "crawl":
            loaded = sources.load_crawl_output(
                Path(args.crawl_output or paths.CRAWL_OUTPUT_FILE), skip_thin=args.skip_thin
            )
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
        return _integrate_loaded(args, loaded, index)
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
        return _integrate_loaded(args, loaded, index)
    finally:
        index.writer.end_run()


def _integrate_loaded(
    args: argparse.Namespace, loaded: sources.LoadedPages, index: _Index | None
) -> int:
    source, dry_run = args.source, args.dry_run
    embedder = index.embedder if index else None
    writer = index.writer if index else None

    # 3. Integrate. Pages the crawl lost count against the run, and only a
    #    crawl at full limits can make this a full refresh.
    if source == "seeds":
        scope = SCOPE_SEEDS
    elif args.limited or not loaded.crawl_was_full:
        scope = SCOPE_LIMITED
    else:
        scope = SCOPE_FULL
    try:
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
        )
    except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
        return _failed(source, dry_run, f"Run aborted: {exc}", args)

    summary.crawl = loaded.crawl_summary

    # 4. Record the run in the index.
    if index is not None:
        _record(summary, index, args)

    _publish(summary, args)
    return summary.exit_code(args.max_failure_rate)


def cmd_run(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

    try:
        _apply_page_selection(crawler)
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
        controller = crawler.CrawlController()
        discovered = crawler.crawl(controller=controller)
        if controller.stop_requested.is_set() and not controller.embed_requested.is_set():
            log.info("Crawl stopped by operator; skipping integration.")
            return EXIT_OK
        if not discovered:
            log.error("The crawl captured no pages; nothing to integrate.")
            return EXIT_FAILED
        args.source = "crawl"
        args.crawl_output = str(crawler.DISCOVERED_URLS_FILE)
        # A crawl the operator cut short with "embed" did not cover the site. The
        # crawler has recorded that in its output, which is what decides the scope.
        return cmd_integrate(args, index)
    finally:
        if index is not None:
            index.writer.end_run()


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
    Knowledge freshness: a *full* refresh (the whole crawl, at full limits)
    succeeded recently. A run that refreshed only the seed list, or a limited
    trial, proves the job is alive but says nothing about the index's content.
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
            if r.get("scope") == SCOPE_FULL
            and r.get("status") in acceptable
            and (r.get("updated") or 0) + (r.get("unchanged") or 0) >= args.min_pages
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="owe-index-builder", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    crawl = commands.add_parser("crawl", help="Scrape oregonstate.edu from the seed list.")
    crawl.add_argument("--output", help="Where to write the crawl output (JSON).")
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
    _add_integrate_options(run)
    run.set_defaults(func=cmd_run, seeds=None, crawl_output=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_logging()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
