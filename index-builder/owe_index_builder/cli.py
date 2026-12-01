"""Command line for the index builder.

    owe-index-builder crawl                      scrape; write discovered_urls.json
    owe-index-builder integrate --source crawl   integrate the crawler's output
    owe-index-builder integrate --source seeds   integrate the seed list only
    owe-index-builder run                        crawl, then integrate what was crawled
    owe-index-builder freshness                  exit 1 unless a run finished recently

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
from datetime import UTC, datetime
from pathlib import Path

from owe_index import ConfigError, GenAIEmbedder, IndexSettings
from owe_index_builder import paths
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.pipeline import DEFAULT_WORKERS, integrate
from owe_index_builder.integrate.summary import (
    DEFAULT_MAX_FAILURE_RATE,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_PARTIAL,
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


def _open_store(settings: IndexSettings):
    from owe_index.firestore_store import FirestoreIndexWriter

    return FirestoreIndexWriter(settings)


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


def _failed(source: str, dry_run: bool, message: str, args: argparse.Namespace) -> int:
    summary = RunSummary(source=source, dry_run=dry_run, fatal_error=message).finish()
    log.error(message)
    _publish(summary, args)
    return EXIT_FAILED


def cmd_crawl(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

    if args.output:
        crawler.DISCOVERED_URLS_FILE = Path(args.output)
    discovered = crawler.crawl()
    if not discovered:
        log.error("The crawl captured no pages; failing so the run is not reported as a success.")
        return EXIT_FAILED
    return EXIT_OK


def cmd_integrate(args: argparse.Namespace) -> int:
    source, dry_run = args.source, args.dry_run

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

    # 2. Open the embedder and the store, unless this is a dry run.
    embedder = writer = None
    settings: IndexSettings | None = None
    if not dry_run:
        try:
            settings = IndexSettings.from_env()
            embedder = GenAIEmbedder(settings.api_key)
            writer = _open_store(settings)
        except ConfigError as exc:
            return _failed(source, dry_run, str(exc), args)
        log.info("Index: Firestore collection %s", settings.collection)

    # 3. Integrate.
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
        )
    except Exception as exc:  # noqa: BLE001 - e.g. the store is unreachable
        return _failed(source, dry_run, f"Run aborted: {exc}", args)

    summary.crawl = dict(loaded.crawl_metadata.get("summary") or {})
    if settings is not None:
        summary.collection = settings.collection
    code = summary.exit_code(args.max_failure_rate)

    # 4. Record the run in the index, so freshness can be checked there.
    if writer is not None:
        run_id = summary.started_at.replace(":", "").replace("+", "Z")[:17] + uuid.uuid4().hex[:6]
        try:
            writer.record_run(run_id, summary.to_dict(args.max_failure_rate))
        except Exception as exc:  # noqa: BLE001
            log.error("Could not record the run in the index: %s", exc)
            code = max(code, EXIT_PARTIAL)

    _publish(summary, args)
    return code


def cmd_run(args: argparse.Namespace) -> int:
    from owe_index_builder.scrape import crawler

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
    return cmd_integrate(args)


def cmd_freshness(args: argparse.Namespace) -> int:
    """Exit 1 unless a run finished recently enough, with a status that is acceptable."""
    try:
        writer = _open_store(IndexSettings.from_env(require_api_key=False))
        latest = writer.latest_run()
    except Exception as exc:  # noqa: BLE001 - an unreadable store is itself an alarm
        print(f"STALE: could not read run records: {exc}")
        return EXIT_FAILED

    if not latest or not latest.get("finished_at"):
        print("STALE: the index holds no record of a finished index-builder run.")
        return EXIT_FAILED

    finished = datetime.fromisoformat(latest["finished_at"])
    age_hours = (datetime.now(UTC) - finished).total_seconds() / 3600
    status = latest.get("status", "unknown")
    detail = (
        f"last run finished {age_hours:.1f}h ago ({latest['finished_at']}), status {status}, "
        f"source {latest.get('source')}, updated {latest.get('updated')}, "
        f"unchanged {latest.get('unchanged')}, failed {latest.get('failed')}"
    )
    if age_hours > args.max_age_hours:
        print(f"STALE: {detail}; limit is {args.max_age_hours}h.")
        return EXIT_FAILED
    if status == "failed" or (status == "partial" and args.strict):
        print(f"UNHEALTHY: {detail}.")
        return EXIT_FAILED
    print(f"FRESH: {detail}.")
    return EXIT_OK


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
        "freshness", help="Check that a run finished recently (exit 1 if not). Read-only."
    )
    fresh.add_argument("--max-age-hours", type=float, default=36.0)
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
