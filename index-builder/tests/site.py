"""A fixture site the real crawler crawls, with every request served from memory.

``home.html`` and ``dining.html`` are the fixture pages on disk; the rest are
built here. A test changes the site between runs (a page dies, moves, loses
its last link) and runs the Index Builder's command line again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

FIXTURE_SITE = Path(__file__).parent / "fixtures" / "site"

HOME = "https://oregonstate.edu/"
DINING = "https://dining.oregonstate.edu/hours"
STUB = "https://oregonstate.edu/stub"
MENU = "https://oregonstate.edu/menu"
DEEP = "https://oregonstate.edu/deep"
LEVEL3 = "https://oregonstate.edu/deep/level-3"
LEVEL4 = "https://oregonstate.edu/deep/level-4"
OLD = "https://oregonstate.edu/old-address"
NEW = "https://oregonstate.edu/new-address"
LICENSING = "https://advantage.oregonstate.edu/ip-licensing"
FORMS = "https://advantage.oregonstate.edu/ip-licensing/forms"
ADVANTAGE_NEWS = "https://advantage.oregonstate.edu/news"
ORPHAN = "https://oregonstate.edu/orphan"
PROGRAMS = [f"https://oregonstate.edu/programs/{name}" for name in "abcdefgh"]


def page(title: str, links: tuple[str, ...] = (), words: int = 40) -> str:
    """A page of ``words`` words of its own, linking to ``links``."""
    slug = "".join(ch for ch in title.lower() if ch.isalnum())
    body = " ".join(f"{slug}{i}" for i in range(words))
    anchors = " ".join(f'<a href="{link}">{link}</a>' for link in links)
    return (
        f"<html><head><title>{title}</title></head><body><main>"
        f"<p>{body}</p><p>{anchors}</p></main></body></html>"
    )


def sitemap(entries: dict[str, str]) -> bytes:
    """A sitemap listing each URL, with a <lastmod> when one is given."""
    urls = "".join(
        f"<url><loc>{url}</loc>" + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "") + "</url>"
        for url, lastmod in entries.items()
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    ).encode()


@dataclass
class Redirect:
    to: str


@dataclass
class Site:
    """url -> the page's HTML, an HTTP status to fail with, or a Redirect."""

    pages: dict[str, str | int | Redirect] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)  # robots.txt and sitemaps
    fetched: list[str] = field(default_factory=list)
    files_fetched: list[str] = field(default_factory=list)

    def fetch_page(self, crawler):
        """A stand-in for ``crawler.fetch_page``."""

        def fetch(url, rate_limiter=None, referrer=None):
            self.fetched.append(url)
            entry = self.pages.get(url, 404)
            final_url, redirected = url, False
            if isinstance(entry, Redirect):
                final_url, redirected = entry.to, True
                entry = self.pages.get(entry.to, 404)
            if not isinstance(entry, str):
                return crawler.FetchResult(
                    status_code=entry, final_url=final_url, error=f"HTTP {entry}"
                )
            title, text = crawler._extract_text_and_title(entry)
            return crawler.FetchResult(
                html=entry, text=text, title=title, status_code=200, final_url=final_url,
                content_type="text/html", latency_ms=1, redirected=redirected,
            )  # fmt: skip

        return fetch

    def fetch_file(self, url: str) -> bytes | None:
        """A stand-in for the sitemap fetcher."""
        self.files_fetched.append(url)
        return self.files.get(url)


def fixture_site() -> Site:
    """The site as it stands before a test changes it.

    home -> menu, dining, stub;  menu -> eight program pages;  stub (short) -> deep;  deep -> level-3 -> level-4,
    old-address, ip-licensing;  ip-licensing -> forms, news, home.
    The orphan exists, and a sitemap lists it, but no page links to it.
    """
    return Site(
        pages={
            HOME: (FIXTURE_SITE / "home.html").read_text(encoding="utf-8"),
            DINING: (FIXTURE_SITE / "dining.html").read_text(encoding="utf-8"),
            STUB: f"<html><head><title>Stub</title></head><body><p>Coming soon.</p>"
            f'<a href="{DEEP}">deep</a></body></html>',
            MENU: page("Menu", tuple(PROGRAMS)),
            **{url: page(f"Program {url[-1]}") for url in PROGRAMS},
            DEEP: page("Deep", (LEVEL3, OLD, LICENSING)),
            LEVEL3: page("Level three", (LEVEL4,)),
            LEVEL4: page("Level four"),
            OLD: page("Address"),
            LICENSING: page("Licensing", (FORMS, ADVANTAGE_NEWS, HOME)),
            FORMS: page("Forms", (LICENSING,)),
            ADVANTAGE_NEWS: page("News"),
            ORPHAN: page("Orphan"),
        },
    )
