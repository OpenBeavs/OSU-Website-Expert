"""An interrupted crawl is never a full refresh, however it is integrated.

The crawler records in its output whether it ran to its own end. These tests
run the real crawler (fetches served from memory), interrupt it the way an
operator does, and then integrate the output with a *separate* command, as the
scheduled workflow's two jobs do.
"""

from __future__ import annotations

import json

import pytest

from owe_index.stores.firestore import FirestoreIndexWriter
from owe_index_builder import cli
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.sources import load_crawl_output
from owe_index_builder.testing import word_chunker

from .conftest import HOME, SETTINGS

SITE_PAGES = 150
STOP_AFTER = 120  # well past freshness's default --min-pages of 100


def page_url(i: int) -> str:
    return f"https://oregonstate.edu/unit-{i}"


def page_html(i: int) -> str:
    body = f"Unit {i} of Oregon State University offers courses, advising, and research. " * 4
    return f"<html><head><title>Unit {i}</title></head><body><p>{body}</p></body></html>"


HOME_HTML = (
    "<html><head><title>Oregon State University</title></head><body><p>"
    + "Oregon State University is a public research university in Corvallis. " * 4
    + "</p>"
    + "".join(f'<a href="{page_url(i)}">Unit {i}</a>' for i in range(SITE_PAGES))
    + "</body></html>"
)


@pytest.fixture
def crawl_site(monkeypatch, tmp_path):
    """Run the real crawler over a 151-page site; optionally interrupt it."""
    from owe_index_builder.scrape import crawler

    output = tmp_path / "discovered_urls.json"
    monkeypatch.setattr(crawler.RobotsChecker, "can_fetch", lambda self, url: True)
    monkeypatch.setattr(crawler, "CRAWL_DELAY", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_JITTER", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_MAX_PAGES", 5000)  # full limits: only an
    monkeypatch.setattr(crawler, "CRAWL_MAX_DEPTH", 3)  # interruption can make it limited
    monkeypatch.setattr(crawler, "MIN_TEXT_WORDS", 5)
    monkeypatch.setattr(crawler, "_EXCLUSIONS", [])
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", output)

    def crawl(operator_command: str | None = None):
        controller = crawler.CrawlController()
        fetched = []

        def fake_fetch(url, rate_limiter=None, referrer=None):
            fetched.append(url)
            if operator_command and len(fetched) == STOP_AFTER:
                controller._handle(operator_command)  # what typing the command does
            html = HOME_HTML if url == HOME else page_html(int(url.rsplit("-", 1)[1]))
            title, text = crawler._extract_text_and_title(html)
            return crawler.FetchResult(
                html=html, text=text, title=title, status_code=200, final_url=url,
                content_type="text/html", latency_ms=1,
            )  # fmt: skip

        monkeypatch.setattr(crawler, "fetch_page", fake_fetch)
        crawler.crawl(seed_urls=[HOME], controller=controller)
        return output

    return crawl


@pytest.fixture
def offline_cli(monkeypatch, client, embedder):
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("GOOGLE_API_KEY", "unused")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        cli, "_open_store", lambda settings: FirestoreIndexWriter(SETTINGS, client=client)
    )
    monkeypatch.setattr(cli, "_open_embedder", lambda settings: embedder)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(40), **kw)
    )

    def no_network(url):
        raise AssertionError(f"test tried to fetch {url}")

    monkeypatch.setattr(sources, "fetch_page", no_network)
    return client


def only_run(client) -> dict:
    runs = list(client.docs("osu-knowledge-runs").values())
    assert len(runs) == 1
    return runs[0]


@pytest.mark.parametrize(
    "command, stopped_by", [("stop", "operator_stop"), ("embed", "operator_embed")]
)
def test_an_interrupted_standalone_crawl_then_integrate_is_limited_and_not_fresh(
    crawl_site, offline_cli, capsys, command, stopped_by
):
    # 1. A standalone crawl at full limits, interrupted by the operator after it
    #    has already captured more than 100 pages.
    output = crawl_site(operator_command=command)

    metadata = json.loads(output.read_text(encoding="utf-8"))["crawl_metadata"]
    assert metadata["completed"] is False and metadata["stopped_by"] == stopped_by
    assert metadata["config"]["max_pages"] == 5000 and metadata["config"]["max_depth"] == 3
    captured = len(load_crawl_output(output).pages)
    assert 100 < captured < SITE_PAGES + 1  # plenty of pages, but not the whole site

    # 2. A separate `integrate`, as the workflow's second job runs it. Nothing
    #    here knows about the operator's command except the crawl output.
    assert cli.main(["integrate", "--source", "crawl", "--crawl-output", str(output)]) == 0
    run = only_run(offline_cli)
    assert run["scope"] == "limited"
    assert run["crawl_interrupted"] is True
    assert run["status"] == "ok" and run["updated"] == captured > 100
    assert "interrupted before it finished" in capsys.readouterr().out

    # 3. Freshness still fails, although the run was recent, succeeded, and
    #    indexed more pages than --min-pages asks for.
    assert cli.main(["freshness"]) == 1
    out = capsys.readouterr().out
    assert "JOB OK" in out and "scope limited" in out
    assert "KNOWLEDGE STALE" in out


def test_the_same_crawl_left_to_finish_is_a_full_refresh_and_fresh(crawl_site, offline_cli, capsys):
    output = crawl_site()

    metadata = json.loads(output.read_text(encoding="utf-8"))["crawl_metadata"]
    assert metadata["completed"] is True and metadata["stopped_by"] is None

    assert cli.main(["integrate", "--source", "crawl", "--crawl-output", str(output)]) == 0
    run = only_run(offline_cli)
    assert run["scope"] == "full" and run["crawl_interrupted"] is False
    assert run["updated"] == SITE_PAGES + 1

    assert cli.main(["freshness"]) == 0
    assert "KNOWLEDGE FRESH" in capsys.readouterr().out


def test_a_crawl_output_that_does_not_say_it_completed_is_limited(
    offline_cli, crawl_output, capsys
):
    """Outputs written before the crawler recorded completion, or edited by hand."""
    from .conftest import crawl_entry

    urls = {page_url(i): crawl_entry(f"unit{i} " * 40) for i in range(120)}
    path = crawl_output(urls, completed=None)
    assert "completed" not in json.loads(path.read_text(encoding="utf-8"))["crawl_metadata"]

    assert cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path)]) == 0
    assert only_run(offline_cli)["scope"] == "limited"
    assert cli.main(["freshness"]) == 1
    assert "KNOWLEDGE STALE" in capsys.readouterr().out


def test_an_interrupted_crawl_cannot_be_promoted_by_omitting_the_limited_flag(
    offline_cli, crawl_output
):
    from .conftest import crawl_entry

    urls = {page_url(i): crawl_entry(f"unit{i} " * 40) for i in range(120)}
    path = crawl_output(urls, completed=False)

    cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path)])
    assert only_run(offline_cli)["scope"] == "limited"
