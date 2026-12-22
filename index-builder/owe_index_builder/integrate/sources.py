"""Where the pages to integrate come from.

``crawl``  The crawler's output file. Each entry already carries the page's
           cleaned text, so nothing is fetched again.
``seeds``  The seed list only. Each seed URL is fetched and cleaned here.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from owe_index_builder.integrate.text import clean_and_extract

log = logging.getLogger("owe-index-builder")

REQUEST_TIMEOUT = 30  # seconds
MAX_RETRIES = 3
RETRY_BACKOFF = 2  # seconds (exponential base)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


# A crawl at these limits or above could have reached the whole site. They are
# the crawler's defaults and the scheduled workflow's. A crawl below either one
# is a trial, and integrating it does not count as refreshing the index.
FULL_CRAWL_MAX_PAGES = 5000
FULL_CRAWL_MAX_DEPTH = 3


class SourceError(RuntimeError):
    """The input cannot be used at all (missing, unreadable, or empty)."""


@dataclass(frozen=True)
class PageInput:
    url: str
    title: str
    text: str
    thin: bool = False


@dataclass(frozen=True)
class InputFailure:
    url: str
    stage: str
    error: str


@dataclass(frozen=True)
class CrawlRules:
    """How a crawl's output is read under the page-selection rules.

    Given these, a page that redirected is indexed under the address it
    redirected to, and the output may hold no pages at all (a daily run on a
    day nothing changed). Without them the output is read as it always was.
    """

    normalize: Callable[[str], str]
    # Whether an address may be indexed: on the site, in scope, not excluded.
    in_scope: Callable[[str], bool]


@dataclass
class LoadedPages:
    pages: list[PageInput] = field(default_factory=list)
    failures: list[InputFailure] = field(default_factory=list)
    empty: int = 0  # entries with no text to index
    thin_skipped: int = 0
    crawl_metadata: dict[str, Any] = field(default_factory=dict)
    # What the crawl learned about addresses, which decides what leaves the index.
    reached: set[str] = field(default_factory=set)  # fetched, whether or not indexed
    thin_urls: set[str] = field(default_factory=set)  # fetched, too short to index
    # old address -> the address it redirected to, or "" when that is off the site
    redirects: dict[str, str] = field(default_factory=dict)
    # address -> {"status_code", "error"} for each page the crawler could not fetch
    crawl_failures: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def page_cap_hit(self) -> bool:
        """The page cap stopped the crawl with pages still queued."""
        return self.crawl_metadata.get("page_cap_hit") is True

    @property
    def crawl_mode(self) -> str:
        return str((self.crawl_metadata.get("config") or {}).get("mode") or "")

    @property
    def scope_prefixes(self) -> list[str]:
        return [
            str(p) for p in (self.crawl_metadata.get("config") or {}).get("scope_prefixes") or []
        ]

    @property
    def crawl_summary(self) -> dict[str, Any]:
        return dict(self.crawl_metadata.get("summary") or {})

    @property
    def crawl_failed(self) -> int:
        """Pages the crawler tried and could not fetch."""
        return int(self.crawl_summary.get("pages_failed") or 0)

    @property
    def crawl_domains_blocked(self) -> list[str]:
        """Domains the crawler gave up on; their remaining pages were never tried."""
        return [str(d) for d in self.crawl_summary.get("domains_circuit_broken") or []]

    @property
    def crawl_completed(self) -> bool:
        """Whether the crawler recorded that it ran to its own end.

        The crawler writes ``completed`` into its output. An operator's "stop"
        or "embed" makes it false. An output without the field (written by an
        older crawler, or by hand) is treated as not completed: a run is a
        full refresh only when the crawl says so.
        """
        return self.crawl_metadata.get("completed") is True

    @property
    def crawl_was_full(self) -> bool:
        """Whether the crawl could have reached the whole site: it ran to its
        own end, at limits no lower than the full ones."""
        if not self.crawl_completed:
            return False
        config = self.crawl_metadata.get("config") or {}
        try:
            return (
                int(config.get("max_pages") or 0) >= FULL_CRAWL_MAX_PAGES
                and int(config.get("max_depth") or 0) >= FULL_CRAWL_MAX_DEPTH
            )
        except (TypeError, ValueError):
            return False


def read_url_list(path: Path) -> list[str]:
    """Read URLs from a text file (one per line, ``#`` comments allowed)."""
    if not path.exists():
        raise SourceError(f"Seed file not found: {path}")
    urls = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    if not urls:
        raise SourceError(f"Seed file lists no URLs: {path}")
    return urls


def load_crawl_output(
    path: Path, *, skip_thin: bool = False, rules: CrawlRules | None = None
) -> LoadedPages:
    """Load the pages the crawler captured.

    Raises ``SourceError`` when the file is missing, is not the crawler's
    format, or holds no pages: a run with nothing to integrate must not pass
    as a success. Under ``rules`` an output with no pages is allowed, and the
    run's summary decides whether that is a failure.
    """
    if not path.exists():
        raise SourceError(f"Crawl output not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SourceError(f"Crawl output is not readable JSON: {path} ({exc})") from exc

    entries = data.get("urls") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise SourceError(f"Crawl output has no 'urls' object: {path}")
    if not entries and rules is None:
        raise SourceError(f"Crawl output lists no pages: {path}")

    loaded = LoadedPages(crawl_metadata=dict(data.get("crawl_metadata") or {}))
    failed = data.get("failed")
    for url, meta in (failed if isinstance(failed, dict) else {}).items():
        meta = meta if isinstance(meta, dict) else {}
        loaded.crawl_failures[url] = {
            "status_code": meta.get("status_code"),
            "error": str(meta.get("error") or ""),
        }
    for url, meta in entries.items():
        meta = meta if isinstance(meta, dict) else {}
        text = (meta.get("text") or "").strip()
        thin = bool(meta.get("thin"))
        loaded.reached.add(url)
        if rules is not None and meta.get("redirected") and meta.get("final_url"):
            target = rules.normalize(str(meta["final_url"]))
            if target != url:
                # The page lives at the address it redirected to (Q12).
                if not rules.in_scope(target):
                    loaded.redirects[url] = ""
                    continue
                loaded.redirects[url] = target
                loaded.reached.add(target)
                url = target
        if thin:
            loaded.thin_urls.add(url)
        if not text:
            loaded.empty += 1
            continue
        if thin and skip_thin:
            loaded.thin_skipped += 1
            continue
        loaded.pages.append(
            PageInput(url=url, title=meta.get("title") or "Untitled", text=text, thin=thin)
        )
    return loaded


def fetch_page(url: str) -> str:
    """Fetch raw HTML with retries and exponential backoff. Raises on failure."""
    import requests

    last_error: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(
                url,
                timeout=REQUEST_TIMEOUT,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            response.raise_for_status()
            return response.text
        except requests.RequestException as exc:
            last_error = exc
            if attempt < MAX_RETRIES:
                backoff = RETRY_BACKOFF**attempt
                log.warning(
                    "Fetch attempt %d/%d failed for %s: %s -- retrying in %ds",
                    attempt,
                    MAX_RETRIES,
                    url,
                    exc,
                    backoff,
                )
                time.sleep(backoff)
    raise RuntimeError(f"all {MAX_RETRIES} fetch attempts failed: {last_error}")


def load_seed_pages(path: Path, *, fetcher: Callable[[str], str] = fetch_page) -> LoadedPages:
    """Fetch and clean each seed URL. A failed fetch is recorded, not hidden."""
    loaded = LoadedPages()
    for url in read_url_list(path):
        try:
            title, text = clean_and_extract(fetcher(url))
        except Exception as exc:  # noqa: BLE001 - every failure is reported in the summary
            loaded.failures.append(InputFailure(url=url, stage="fetch", error=str(exc)))
            continue
        if not text:
            loaded.empty += 1
            continue
        loaded.pages.append(PageInput(url=url, title=title, text=text))
    return loaded
