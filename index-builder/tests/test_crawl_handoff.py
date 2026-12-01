"""The crawler's real output feeds integration, with every fetch served from fixtures."""

from __future__ import annotations

import json

import pytest

from owe_index_builder.integrate.pipeline import integrate
from owe_index_builder.integrate.sources import load_crawl_output

from .conftest import DINING, FIXTURE_SITE, HOME, STUB

PAGES = {
    HOME: (FIXTURE_SITE / "home.html").read_text(encoding="utf-8"),
    DINING: (FIXTURE_SITE / "dining.html").read_text(encoding="utf-8"),
    STUB: "<html><head><title>Stub</title></head><body><p>Coming soon.</p></body></html>",
}


@pytest.fixture
def offline_crawler(monkeypatch, tmp_path):
    """The real crawler with fetching, robots.txt, and delays replaced."""
    from owe_index_builder.scrape import crawler

    fetched: list[str] = []

    def fake_fetch(url, rate_limiter=None, referrer=None):
        fetched.append(url)
        html = PAGES.get(url)
        if html is None:
            return crawler.FetchResult(status_code=404, final_url=url, error="HTTP 404")
        title, text = crawler._extract_text_and_title(html)
        return crawler.FetchResult(
            html=html, text=text, title=title, status_code=200, final_url=url,
            content_type="text/html", latency_ms=1,
        )  # fmt: skip

    monkeypatch.setattr(crawler, "fetch_page", fake_fetch)
    monkeypatch.setattr(crawler.RobotsChecker, "can_fetch", lambda self, url: True)
    monkeypatch.setattr(crawler, "CRAWL_DELAY", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_JITTER", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_MAX_DEPTH", 2)
    monkeypatch.setattr(crawler, "MIN_TEXT_WORDS", 20)
    monkeypatch.setattr(crawler, "_EXCLUSIONS", [])
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", tmp_path / "discovered_urls.json")
    crawler.fetched = fetched
    return crawler


def test_crawler_output_is_what_integration_consumes(
    offline_crawler, client, writer, embedder, chunker
):
    crawler = offline_crawler
    discovered = crawler.crawl(seed_urls=[HOME], controller=crawler.CrawlController())

    # The crawler followed the home page's links and wrote its output file.
    assert set(discovered) == {HOME, DINING, STUB}
    output = json.loads(crawler.DISCOVERED_URLS_FILE.read_text(encoding="utf-8"))
    assert output["crawl_metadata"]["summary"]["pages_crawled"] == 3
    assert output["urls"][STUB]["thin"] is True

    # Integration reads that file and indexes all crawled pages, not just the seed.
    loaded = load_crawl_output(crawler.DISCOVERED_URLS_FILE)
    assert {p.url for p in loaded.pages} == {HOME, DINING, STUB}
    fetches_before = len(crawler.fetched)
    summary = integrate(
        loaded.pages, source="crawl", embedder=embedder, writer=writer, chunker=chunker
    )

    assert summary.updated == 3 and summary.failed == 0
    assert len(crawler.fetched) == fetches_before  # nothing was fetched a second time
    indexed = {doc["url"]: doc for doc in client.docs("osu-knowledge").values()}
    assert set(indexed) == {HOME, DINING, STUB}
    dining_text = " ".join(
        d["text"] for d in client.docs("osu-knowledge").values() if d["url"] == DINING
    )
    assert (
        "Beaver Bytes Cafe" in dining_text and "Navigation that is not content" not in dining_text
    )


def test_seed_and_exclusion_files_moved_with_the_package():
    from owe_index_builder import paths
    from owe_index_builder.scrape import crawler

    assert paths.SEEDS_FILE.name == "seeds.txt" and paths.SEEDS_FILE.is_file()
    assert paths.EXCLUSIONS_FILE.name == "exclusions.txt" and paths.EXCLUSIONS_FILE.is_file()
    assert crawler.load_seed_urls() == ["https://oregonstate.edu/"]
    assert len(crawler.load_exclusions()) > 50
