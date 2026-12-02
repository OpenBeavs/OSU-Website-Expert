"""Fetch errors must not strand URLs that are waiting for a crawler worker."""

import json
from threading import Lock

import pytest


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("all_children_fail", [False, True])
def test_failed_fetches_keep_draining_the_pending_queue(
    monkeypatch, tmp_path, workers, all_children_fail
):
    from owe_index_builder.scrape import crawler

    home = "https://oregonstate.edu/"
    children = [f"https://oregonstate.edu/queue-leaf-{letter}" for letter in "abcdefgh"]
    home_html = (
        "<html><body>"
        + "fixture words " * 30
        + "".join(f'<a href="{url}">Leaf</a>' for url in children)
        + "</body></html>"
    )
    output = tmp_path / "crawl.json"
    fetched = []
    lock = Lock()
    fail_count = len(children) if all_children_fail else workers * 2

    def fetch(url, rate_limiter=None, referrer=None):
        with lock:
            fetched.append(url)
            number = len(fetched) - 1  # home is request zero
        if url != home and number <= fail_count:
            return crawler.FetchResult(error="HTTP 404", status_code=404, final_url=url)
        return crawler.FetchResult(
            html=home_html if url == home else "<html><body>fixture leaf</body></html>",
            text="fixture page words " * 30,
            title="Fixture",
            status_code=200,
            final_url=url,
            content_type="text/html",
            latency_ms=1,
        )

    monkeypatch.setattr(crawler, "fetch_page", fetch)
    monkeypatch.setattr(crawler.RobotsChecker, "can_fetch", lambda self, url: True)
    monkeypatch.setattr(crawler.CrawlController, "start", lambda self, **kwargs: None)
    monkeypatch.setattr(crawler.CrawlController, "check_ctrl_file", lambda *args: None)
    monkeypatch.setattr(crawler, "CRAWL_MAX_WORKERS", workers)
    monkeypatch.setattr(crawler, "CRAWL_MAX_DEPTH", 3)
    monkeypatch.setattr(crawler, "CRAWL_MAX_PAGES", 5000)
    monkeypatch.setattr(crawler, "MIN_TEXT_WORDS", 1)
    monkeypatch.setattr(crawler, "_EXCLUSIONS", [])
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", output)

    discovered = crawler.crawl(seed_urls=[home], controller=crawler.CrawlController())

    assert set(fetched) == {home, *children}
    assert len(fetched) == 1 + len(children)
    assert len(discovered) == 1 + len(children) - fail_count
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["crawl_metadata"]["summary"]["pages_failed"] == fail_count
    assert data["crawl_metadata"]["completed"] is True
