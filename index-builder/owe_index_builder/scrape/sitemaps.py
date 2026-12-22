"""Read the sites' sitemaps.

Sitemaps do two things and no more (Design Brief, "Page selection"): they
choose the daily run's pages, the indexed pages whose date changed, and they
are compared with the weekly crawl as a coverage check. A sitemap never adds
a page to the index: only a chain of links from the seed list does.

A host's sitemaps are the ones its ``robots.txt`` names, or ``/sitemap.xml``
when it names none. A sitemap index is followed to the sitemaps it lists.
Every request goes through the fetcher given, which the command line builds
on the crawler's session and rate limiter, so sitemap requests are spaced
like page requests.
"""

from __future__ import annotations

import gzip
import io
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from urllib.parse import urlparse

log = logging.getLogger("owe-index-builder")

# Bounds on what one host can make a run read.
MAX_FILES_PER_HOST = 50
MAX_SITEMAP_BYTES = 50 * 1024 * 1024  # the sitemap protocol's own limit, uncompressed
MAX_URLS_LISTED = 20

Fetcher = Callable[[str], bytes | None]


@dataclass
class Sitemaps:
    """What the hosts' sitemaps list: each URL, with its date when one is given."""

    # url -> the <lastmod> text, or "" when the entry gives none
    entries: dict[str, str] = field(default_factory=dict)
    hosts_checked: int = 0
    hosts_without: list[str] = field(default_factory=list)
    files_read: int = 0
    errors: list[str] = field(default_factory=list)

    def as_record(self) -> dict:
        return {
            "hosts_checked": self.hosts_checked,
            "hosts_without_sitemap": len(self.hosts_without),
            "files_read": self.files_read,
            "urls_listed": len(self.entries),
            "errors": self.errors[:MAX_URLS_LISTED],
        }


def _parse(body: bytes) -> tuple[list[str], list[tuple[str, str]]]:
    """Return (sitemaps an index lists, (url, lastmod) entries a sitemap lists)."""
    from lxml import etree

    if body[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as unzipped:
            body = unzipped.read(MAX_SITEMAP_BYTES + 1)
    if len(body) > MAX_SITEMAP_BYTES:
        raise ValueError("larger than a sitemap may be")
    # No entities, no network, no oversized trees: a sitemap is untrusted input.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    root = etree.fromstring(body, parser=parser)

    def local(element) -> str:
        return etree.QName(element).localname if isinstance(element.tag, str) else ""

    def child_text(element, name: str) -> str:
        for child in element:
            if local(child) == name:
                return (child.text or "").strip()
        return ""

    nested: list[str] = []
    entries: list[tuple[str, str]] = []
    for element in root:
        loc = child_text(element, "loc")
        if not loc:
            continue
        if local(root) == "sitemapindex" and local(element) == "sitemap":
            nested.append(loc)
        elif local(root) == "urlset" and local(element) == "url":
            entries.append((loc, child_text(element, "lastmod")))
    return nested, entries


def _named_in_robots(body: bytes | None) -> list[str]:
    if not body:
        return []
    found = []
    for line in body.decode("utf-8", errors="replace").splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "sitemap" and value.strip():
            found.append(value.strip())
    return found


def read_sitemaps(
    hosts: Iterable[str],
    *,
    fetch: Fetcher,
    normalize: Callable[[str], str],
    on_site: Callable[[str], bool],
    in_scope: Callable[[str], bool],
) -> Sitemaps:
    """Read every sitemap of ``hosts``. A host with none, or a broken one, is noted, not fatal.

    ``on_site`` says whether a sitemap file may be requested; ``in_scope``
    whether a page it lists is one the crawl could index.
    """
    result = Sitemaps()
    for host in sorted(set(hosts)):
        result.hosts_checked += 1
        queue = [url for url in _named_in_robots(fetch(f"https://{host}/robots.txt"))]
        queue = queue or [f"https://{host}/sitemap.xml"]
        seen: set[str] = set()
        listed_before = len(result.entries)
        files_before = result.files_read
        while queue and len(seen) < MAX_FILES_PER_HOST:
            sitemap_url = queue.pop(0)
            # A sitemap is read only from the site itself, wherever robots.txt points.
            if sitemap_url in seen or not on_site(sitemap_url):
                continue
            seen.add(sitemap_url)
            body = fetch(sitemap_url)
            if body is None:
                continue
            try:
                nested, entries = _parse(body)
            except Exception as exc:  # noqa: BLE001 - one bad sitemap must not stop the run
                result.errors.append(f"{sitemap_url}: {str(exc)[:120]}")
                continue
            result.files_read += 1
            queue.extend(nested)
            for loc, lastmod in entries:
                if urlparse(loc).scheme in ("http", "https") and in_scope(loc):
                    result.entries.setdefault(normalize(loc), lastmod)
        if result.files_read == files_before and len(result.entries) == listed_before:
            result.hosts_without.append(host)
    return result


def changed_since(lastmod: str, since: datetime) -> bool:
    """Whether a sitemap date says the page changed at or after ``since``.

    A date with no time (``2026-12-20``) counts for its whole day, so a page
    changed later on the day of the last run is not missed. An entry with no
    date, or one that cannot be read, says nothing, and is not chosen.
    """
    text = lastmod.strip()
    if not text:
        return False
    try:
        if len(text) <= 10:
            return date.fromisoformat(text) >= since.astimezone(UTC).date()
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp >= since


def changed_pages(
    indexed: Iterable[str],
    sitemaps: Sitemaps,
    since: datetime,
    *,
    normalize: Callable[[str], str],
) -> list[str]:
    """The indexed pages whose sitemap date changed. A page no sitemap lists is never chosen."""
    return sorted(
        url for url in indexed if changed_since(sitemaps.entries.get(normalize(url), ""), since)
    )


def coverage(
    reached: Iterable[str], sitemaps: Sitemaps, *, normalize: Callable[[str], str]
) -> dict:
    """Compare the pages a full crawl reached with the pages the sitemaps list.

    For the run record only. A page a sitemap lists and no link reaches stays
    out of the index; the count says how many there are.
    """
    crawled = {normalize(url) for url in reached}
    listed = set(sitemaps.entries)
    listed_not_reached = sorted(listed - crawled)
    reached_not_listed = sorted(crawled - listed)
    return {
        **sitemaps.as_record(),
        "pages_reached": len(crawled),
        "listed_and_reached": len(listed & crawled),
        "listed_not_reached": len(listed_not_reached),
        "listed_not_reached_examples": listed_not_reached[:MAX_URLS_LISTED],
        "reached_not_listed": len(reached_not_listed),
        "reached_not_listed_examples": reached_not_listed[:MAX_URLS_LISTED],
    }


def site_fetcher(crawler) -> Fetcher:
    """A fetcher on the crawler's session and rate limiter: one request at a time."""
    limiter = crawler.DomainRateLimiter(delay_s=crawler.CRAWL_DELAY)

    def fetch(url: str) -> bytes | None:
        limiter.acquire_slot(url)
        try:
            limiter.wait(url)
            response = crawler._get_session().get(
                url,
                timeout=crawler.REQUEST_TIMEOUT,
                headers=dict(crawler.BROWSER_HEADERS),
                stream=True,
            )
            try:
                if response.status_code != 200:
                    return None
                body = response.raw.read(MAX_SITEMAP_BYTES + 1, decode_content=True)
            finally:
                response.close()
            return body if len(body) <= MAX_SITEMAP_BYTES else None
        except Exception as exc:  # noqa: BLE001 - a host with no sitemap is ordinary
            log.debug("Sitemap fetch failed for %s: %s", url, exc)
            return None
        finally:
            limiter.release_slot(url)

    return fetch
