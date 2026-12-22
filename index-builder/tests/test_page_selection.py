"""Crawl scope, the page-selection rules, and removal, run against the fixture site.

Each test runs the Index Builder's command line. The real crawler crawls the
site in ``site.py``; the store is the in-memory one. The rules come from a
configuration file, as they do in a deployment (Design Brief, "Page selection").
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from owe_index.stores.firestore import FirestoreIndexWriter
from owe_index.testing import MemoryUsageLog
from owe_index_builder import cli
from owe_index_builder.scrape import crawler, sitemaps
from owe_index_builder.testing import word_chunker

from .conftest import SETTINGS
from .site import (
    ADVANTAGE_NEWS,
    DEEP,
    DINING,
    FORMS,
    HOME,
    LEVEL3,
    LEVEL4,
    LICENSING,
    MENU,
    NEW,
    OLD,
    ORPHAN,
    PROGRAMS,
    STUB,
    Redirect,
    fixture_site,
    page,
    sitemap,
)

RUNS = "osu-knowledge-runs"
LINKED = {
    HOME,
    MENU,
    DINING,
    DEEP,
    LEVEL3,
    LEVEL4,
    OLD,
    LICENSING,
    FORMS,
    ADVANTAGE_NEWS,
    *PROGRAMS,
}
TODAY = datetime.now(UTC).date().isoformat()


@pytest.fixture
def site(monkeypatch, tmp_path):
    """The fixture site, with the crawler's requests and delays replaced."""
    site = fixture_site()
    monkeypatch.setattr(crawler, "fetch_page", site.fetch_page(crawler))
    monkeypatch.setattr(sitemaps, "site_fetcher", lambda crawler: site.fetch_file)
    monkeypatch.setattr(crawler.RobotsChecker, "can_fetch", lambda self, url: True)
    monkeypatch.setattr(crawler.CrawlController, "start", lambda self, **kwargs: None)
    monkeypatch.setattr(crawler.CrawlController, "check_ctrl_file", lambda *args: None)
    monkeypatch.setattr(crawler, "CRAWL_DELAY", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_JITTER", 0.0)
    monkeypatch.setattr(crawler, "CRAWL_MAX_WORKERS", 1)  # one page at a time, in order
    monkeypatch.setattr(crawler, "_EXCLUSIONS", [])
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", tmp_path / "discovered_urls.json")
    monkeypatch.setattr(crawler, "load_seed_urls", lambda: [HOME])
    return site


@pytest.fixture
def builder(monkeypatch, tmp_path, client, embedder, site):
    """The command line over an in-memory store, with a configuration file.

    ``builder.run(...)`` runs ``owe-index-builder run`` and returns the exit
    code; ``builder.config(text)`` rewrites the file; ``builder.without_config()``
    runs as ``etl.yml`` does.
    """
    writer = FirestoreIndexWriter(SETTINGS, client=client)
    usage = MemoryUsageLog()
    config = tmp_path / "owe.toml"
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("GOOGLE_API_KEY", "unused")
    monkeypatch.setenv("OWE_CONFIG", str(config))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(cli, "_open_store", lambda settings: writer)
    monkeypatch.setattr(cli, "_open_embedder", lambda settings: embedder)
    monkeypatch.setattr(cli, "_open_usage", lambda settings: usage)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )

    class Builder:
        def __init__(self):
            self.writer, self.usage, self.site = writer, usage, site
            self.config()

        def config(self, page_selection: str = "", rest: str = "") -> None:
            if "short_page_words" not in page_selection:
                page_selection += "\nshort_page_words = 20"
            config.write_text(f"[page_selection]\n{page_selection}\n{rest}\n", encoding="utf-8")

        def without_config(self) -> None:
            monkeypatch.delenv("OWE_CONFIG")

        def run(self, *options: str) -> int:
            site.fetched.clear()
            return cli.main(["run", *options])

        def indexed(self) -> set[str]:
            return set(writer.load_page_states())

        def searchable(self) -> set[str]:
            return {doc["url"] for doc in client.docs("osu-knowledge").values()}

        def records(self) -> list[dict]:
            return sorted(client.docs(RUNS).values(), key=lambda r: r["finished_at"])

        def last_record(self) -> dict:
            return self.records()[-1]

    return Builder()


# -- the rules of the crawl ------------------------------------------------------


def test_weekly_crawl_has_no_depth_limit_and_follows_short_pages_without_indexing_them(builder):
    assert builder.run("--mode", "weekly") == 0

    # The stub is under 20 words: its link to /deep was followed, and it is not indexed.
    # level-4 is four links from the seed, past the old limit of three.
    assert STUB in builder.site.fetched
    assert builder.indexed() == builder.searchable() == LINKED
    record = builder.last_record()
    assert (record["status"], record["scope"], record["mode"]) == ("ok", "full", "weekly")
    assert record["thin_skipped"] == 1
    assert record["settings"]["page_selection"]["short_page_words"] == 20


def test_a_page_no_link_reaches_is_not_indexed_even_if_a_sitemap_lists_it(builder):
    builder.site.files["https://oregonstate.edu/sitemap.xml"] = sitemap(
        {ORPHAN: TODAY, HOME: TODAY}
    )

    assert builder.run("--mode", "weekly") == 0

    assert ORPHAN not in builder.site.fetched and ORPHAN not in builder.indexed()
    # The coverage check says so in the run record, and adds nothing to the index.
    coverage = builder.last_record()["sitemaps"]
    assert coverage["listed_not_reached"] == 1
    assert coverage["listed_not_reached_examples"] == [ORPHAN]
    assert coverage["listed_and_reached"] == 1
    assert coverage["reached_not_listed"] == len(LINKED | {STUB}) - 1


def test_the_coverage_check_is_a_setting(builder):
    builder.config("sitemaps_check_coverage = false")
    assert builder.run("--mode", "weekly") == 0
    assert builder.site.files_fetched == [] and builder.last_record()["sitemaps"] == {}


def test_the_depth_limit_and_the_short_page_length_are_settings(builder):
    builder.config("max_depth = 1")
    assert builder.run("--mode", "weekly") == 0
    assert builder.indexed() == {
        HOME,
        MENU,
        DINING,
    }  # the stub is reached, short, and not followed on

    builder.config("short_page_words = 0\nmax_depth = 1")
    assert builder.run("--mode", "weekly") == 0
    assert builder.indexed() == {HOME, MENU, DINING, STUB}  # no page is too short


def test_a_crawl_that_reaches_the_page_cap_is_recorded_as_failed(builder, capsys):
    builder.config("page_cap = 3")

    assert builder.run("--mode", "weekly") == 1

    record = builder.last_record()
    assert (record["status"], record["scope"], record["page_cap_hit"]) == ("failed", "limited", 3)
    assert any("page cap of 3" in problem for problem in record["problems"])
    assert "Page cap reached" in capsys.readouterr().out
    # What it fetched is still refreshed, and it says nothing about the pages it did not reach.
    assert len(builder.indexed()) == 3 and record["removed"] == 0
    assert record["removal_withheld"]
    # A failed run is not a refresh.
    assert record["refresh"]["ok"] is False


def test_a_cap_the_crawl_does_not_reach_fails_nothing(builder):
    builder.config(f"page_cap = {len(LINKED) + 1}")  # every page and the stub, exactly
    assert builder.run("--mode", "weekly") == 0
    assert builder.last_record()["page_cap_hit"] == 0


def test_with_no_configuration_file_the_crawl_behaves_as_before(builder, monkeypatch):
    builder.without_config()
    monkeypatch.setattr(crawler, "MIN_TEXT_WORDS", 20)  # as CRAWL_MIN_WORDS=20 would
    monkeypatch.setattr(crawler, "CRAWL_MAX_DEPTH", 1)
    # The store as etl.yml has it: Firestore, which keeps no usage log.
    monkeypatch.setattr(cli, "_open_usage", lambda settings: settings.usage_reports())

    assert builder.run() == 0

    # The depth limit holds, the stub is indexed and its links are not followed, and
    # nothing is removed or counted.
    assert builder.indexed() == {HOME, MENU, DINING, STUB}
    record = builder.last_record()
    assert record["settings"] == {} and record["refresh"] == {} and record["mode"] == ""
    assert record["removed"] == 0 and record["sitemaps"] == {}
    assert builder.site.files_fetched == []
    assert record["ingestion"] == {} and record["usage_error"] == ""


def test_a_mode_needs_a_configuration_file(builder, capsys):
    builder.without_config()
    assert builder.run("--mode", "weekly") == 1
    assert builder.site.fetched == []
    assert "--mode needs a deployment configuration file" in capsys.readouterr().out


def test_a_run_with_a_configuration_file_and_no_mode_crawls_the_site_and_removes_nothing_unseen(
    builder,
):
    assert builder.run("--mode", "weekly") == 0
    del builder.site.pages[LEVEL4]  # now answers 404
    builder.site.pages[HOME] = builder.site.pages[HOME].replace(DINING, HOME)  # dining unlinked

    assert builder.run() == 2  # partial: one page could not be fetched

    record = builder.last_record()
    assert (record["scope"], record["mode"]) == ("full", "")
    # The page it fetched and found gone leaves; the page it did not reach is not counted.
    assert builder.indexed() == LINKED - {LEVEL4}
    assert record["missed_once"] == 0


# -- crawl scope by URL prefix ---------------------------------------------------


def test_a_scoped_run_stays_under_its_prefix(builder):
    assert builder.run("--scope", LICENSING) == 0

    # The crawl starts at the prefix. /news is on the same host but not beneath
    # the prefix, and the home page is off it altogether: neither is requested.
    assert builder.site.fetched == [LICENSING, FORMS]
    assert builder.indexed() == {LICENSING, FORMS}
    record = builder.last_record()
    assert record["scope"] == "limited"  # a subtree is not a refresh of the index
    assert record["crawl"]["pages_crawled"] == 2


def test_a_prefix_is_a_path_not_a_string(builder):
    builder.site.pages["https://advantage.oregonstate.edu/ip-licensing-archive"] = page("Archive")
    builder.site.pages[LICENSING] = page(
        "Licensing", (FORMS, "https://advantage.oregonstate.edu/ip-licensing-archive")
    )
    assert builder.run("--scope", LICENSING + "/") == 0
    assert builder.indexed() == {LICENSING, FORMS}


def test_a_scoped_run_removes_what_it_finds_gone_and_counts_nothing_else(builder):
    assert builder.run("--mode", "weekly") == 0
    del builder.site.pages[FORMS]
    builder.site.pages[LICENSING] = page("Licensing", (FORMS,))

    # Failed as a run, one of its two pages having gone, and the gone page still leaves:
    # a 404 is the site's answer about that page.
    assert builder.run("--scope", LICENSING) == 1

    assert builder.indexed() == LINKED - {FORMS}
    record = builder.last_record()
    assert record["removed_pages"] == [{"url": FORMS, "reason": "HTTP 404"}]
    assert record["missed_once"] == 0  # the pages outside the prefix were not looked for


@pytest.mark.parametrize(
    "prefix", ["https://example.com/ip-licensing", "http://oregonstate.edu/x", "ip-licensing"]
)
def test_a_scope_off_the_site_is_refused_before_any_request(builder, prefix, capsys):
    assert builder.run("--scope", prefix) == 1
    assert builder.site.fetched == []
    assert "--scope must be an https address" in capsys.readouterr().out


def test_a_scope_and_a_mode_cannot_be_combined(builder):
    assert builder.run("--mode", "weekly", "--scope", LICENSING) == 1
    assert builder.site.fetched == []


def test_the_crawl_command_takes_a_scope_too(builder, tmp_path):
    output = tmp_path / "scoped.json"
    assert cli.main(["crawl", "--scope", LICENSING, "--output", str(output)]) == 0
    crawled = json.loads(output.read_text(encoding="utf-8"))
    assert set(crawled["urls"]) == {LICENSING, FORMS}
    assert crawled["crawl_metadata"]["config"]["scope_prefixes"] == [LICENSING]


# -- pages that leave the index (Q12) ---------------------------------------------


def test_a_dead_page_leaves_at_once_and_a_moved_page_is_indexed_at_its_new_address(builder):
    assert builder.run("--mode", "weekly") == 0
    del builder.site.pages[LEVEL4]  # 404
    builder.site.pages[NEW] = builder.site.pages[OLD]
    builder.site.pages[OLD] = Redirect(NEW)

    assert builder.run("--mode", "weekly") == 2  # partial: a page could not be fetched

    assert builder.indexed() == builder.searchable() == (LINKED - {LEVEL4, OLD}) | {NEW}
    record = builder.last_record()
    assert record["removed"] == 2
    assert {(r["url"], r["reason"]) for r in record["removed_pages"]} == {
        (LEVEL4, "HTTP 404"),
        (OLD, f"redirects to {NEW}"),
    }


def test_a_page_that_redirects_off_the_site_leaves_and_nothing_takes_its_place(builder):
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages["https://login.example.com/sso"] = page("Sign in")
    builder.site.pages[OLD] = Redirect("https://login.example.com/sso")

    assert builder.run("--mode", "weekly") == 0

    assert builder.indexed() == LINKED - {OLD}
    assert builder.last_record()["removed_pages"] == [
        {"url": OLD, "reason": "redirects off the site"}
    ]


def test_a_page_that_became_too_short_leaves(builder):
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages[LEVEL4] = page("Level four", words=5)

    assert builder.run("--mode", "weekly") == 0

    assert builder.indexed() == LINKED - {LEVEL4}
    assert builder.last_record()["removed_pages"] == [
        {"url": LEVEL4, "reason": "now too short to index"}
    ]


def test_a_page_that_loses_its_last_link_leaves_after_two_weekly_crawls_in_a_row(builder):
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages[HOME] = builder.site.pages[HOME].replace(DINING, HOME)  # still exists

    assert builder.run("--mode", "weekly") == 0
    assert DINING not in builder.site.fetched
    assert DINING in builder.indexed()  # missed once: still answering
    assert builder.writer.load_page_states()[DINING].missed_sweeps == 1
    record = builder.last_record()
    assert (record["removed"], record["missed_once"]) == (0, 1)

    assert builder.run("--mode", "weekly") == 0
    assert DINING not in builder.indexed() and DINING not in builder.searchable()
    assert builder.last_record()["removed_pages"] == [
        {"url": DINING, "reason": "no link reaches it, 2 weekly crawl(s) in a row"}
    ]


def test_a_page_linked_again_starts_over(builder):
    assert builder.run("--mode", "weekly") == 0
    linked = builder.site.pages[HOME]
    builder.site.pages[HOME] = linked.replace(DINING, HOME)
    assert builder.run("--mode", "weekly") == 0
    assert builder.writer.load_page_states()[DINING].missed_sweeps == 1

    builder.site.pages[HOME] = linked
    assert builder.run("--mode", "weekly") == 0
    assert builder.writer.load_page_states()[DINING].missed_sweeps == 0

    builder.site.pages[HOME] = linked.replace(DINING, HOME)
    assert builder.run("--mode", "weekly") == 0
    assert DINING in builder.indexed()  # one miss again, not two in a row


def test_a_page_that_keeps_failing_with_another_error_leaves_after_two_weekly_crawls(builder):
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages[LEVEL4] = 500

    assert builder.run("--mode", "weekly") == 2
    assert LEVEL4 in builder.indexed()
    assert builder.run("--mode", "weekly") == 2
    assert LEVEL4 not in builder.indexed()
    assert builder.last_record()["removed_pages"] == [
        {"url": LEVEL4, "reason": "could not be fetched (HTTP 500), 2 weekly crawl(s) in a row"}
    ]


def test_the_number_of_weekly_crawls_before_removal_is_a_setting(builder):
    builder.config("weekly_crawls_before_removal = 1")
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages[HOME] = builder.site.pages[HOME].replace(DINING, HOME)
    assert builder.run("--mode", "weekly") == 0
    assert DINING not in builder.indexed()


def test_a_crawl_that_lost_much_of_the_site_removes_nothing(builder):
    assert builder.run("--mode", "weekly") == 0
    for url in (DEEP, DINING, MENU):
        builder.site.pages[url] = 403  # as a firewall block looks

    assert builder.run("--mode", "weekly") == 1  # three of the five pages tried were lost

    assert builder.indexed() == LINKED
    record = builder.last_record()
    assert record["removed"] == 0 and record["missed_once"] == 0
    assert "nothing was removed" in record["removal_withheld"]
    assert all(s.missed_sweeps == 0 for s in builder.writer.load_page_states().values())


def test_a_dry_run_removes_nothing_and_opens_no_store(builder, monkeypatch):
    assert builder.run("--mode", "weekly") == 0
    del builder.site.pages[LEVEL4]
    monkeypatch.setattr(cli, "_open_store", lambda settings: pytest.fail("store opened"))

    assert builder.run("--mode", "weekly", "--dry-run") == 2
    assert LEVEL4 in builder.indexed()


# -- the daily run -----------------------------------------------------------------


def test_a_daily_run_fetches_the_indexed_pages_whose_sitemap_date_changed_and_their_new_links(
    builder,
):
    assert builder.run("--mode", "weekly") == 0
    brand_new = "https://dining.oregonstate.edu/winter-menu"
    builder.site.pages[brand_new] = page("Winter menu")
    builder.site.pages[DINING] = page("Dining hours, revised", (brand_new, HOME))
    builder.site.files["https://oregonstate.edu/sitemap.xml"] = sitemap(
        {HOME: "2020-01-01", DEEP: "", ORPHAN: TODAY}
    )
    builder.site.files["https://dining.oregonstate.edu/robots.txt"] = (
        b"User-agent: *\nSitemap: https://dining.oregonstate.edu/pages.xml\n"
    )
    builder.site.files["https://dining.oregonstate.edu/pages.xml"] = sitemap({DINING: TODAY})

    assert builder.run("--mode", "daily") == 0

    # Only the changed page and the page new to the index were requested. The
    # home page is linked from it but already indexed and unchanged; the orphan
    # is dated today but not indexed, and a sitemap never adds a page.
    assert builder.site.fetched == [DINING, brand_new]
    assert builder.indexed() == LINKED | {brand_new}
    record = builder.last_record()
    assert (record["status"], record["scope"], record["mode"]) == ("ok", "daily", "daily")
    assert (record["updated"], record["removed"]) == (2, 0)
    chosen = record["sitemaps"]
    assert chosen["pages_chosen"] == 1 and chosen["indexed_pages"] == len(LINKED)
    assert chosen["indexed_pages_listed"] == 3  # home, deep, dining
    assert record["refresh"]["ok"] is True and record["refresh"]["last_refresh_scope"] == "daily"


def test_a_daily_run_on_a_day_nothing_changed_requests_no_page_and_is_ok(builder, capsys):
    assert builder.run("--mode", "weekly") == 0
    builder.site.files["https://oregonstate.edu/sitemap.xml"] = sitemap({HOME: "2020-01-01"})

    assert builder.run("--mode", "daily") == 0

    assert builder.site.fetched == []
    record = builder.last_record()
    assert (record["status"], record["scope"], record["pages_total"]) == ("ok", "daily", 0)
    assert record["sitemaps"]["pages_chosen"] == 0
    assert "Index builder run: OK" in capsys.readouterr().out
    assert builder.indexed() == LINKED


def test_a_daily_run_removes_a_changed_page_it_finds_gone_and_counts_no_page_as_missed(builder):
    assert builder.run("--mode", "weekly") == 0
    builder.site.pages[LEVEL4] = 410
    builder.site.files["https://oregonstate.edu/sitemap.xml"] = sitemap({LEVEL4: TODAY})

    assert builder.run("--mode", "daily") == 1  # the one page it tried could not be fetched

    assert builder.indexed() == LINKED - {LEVEL4}
    record = builder.last_record()
    assert record["removed_pages"] == [{"url": LEVEL4, "reason": "HTTP 410"}]
    assert record["missed_once"] == 0


def test_a_daily_run_before_any_refresh_is_refused_without_a_request(builder, capsys):
    assert builder.run("--mode", "daily") == 1
    assert builder.site.fetched == [] and builder.site.files_fetched == []
    assert "Run `--mode weekly` first" in capsys.readouterr().out


def test_with_the_sitemap_choice_switched_off_a_daily_run_crawls_from_the_seed_list(builder):
    builder.config("sitemaps_choose_daily_pages = false")
    assert builder.run("--mode", "daily") == 0
    assert builder.site.files_fetched == []
    assert builder.indexed() == LINKED and builder.last_record()["scope"] == "daily"


def test_a_daily_run_has_no_dry_run(builder):
    assert builder.run("--mode", "daily", "--dry-run") == 1
    assert builder.site.fetched == []


# -- what a run costs (Q13) --------------------------------------------------------


def test_a_run_s_embedding_calls_are_logged_as_ingestion_outside_the_budget(builder):
    builder.config(rest="[embedding]\nusd_per_million = 0.15")

    assert builder.run("--mode", "weekly") == 0

    ((_, call),) = builder.usage.other_calls
    assert (call.purpose, call.estimated, call.model) == ("ingestion", True, "fake-bag-of-words")
    record = builder.last_record()
    assert call.input_tokens == record["embedded_tokens"] > 0
    assert record["ingestion"]["cost_usd"] == f"{call.cost_usd:.6f}" and call.cost_usd > 0
    assert builder.usage.answering_cost_since(datetime(2000, 1, 1, tzinfo=UTC)) == 0

    # A run that embeds nothing logs no call.
    assert builder.run("--mode", "weekly") == 0
    assert len(builder.usage.other_calls) == 1


def test_with_no_embedding_price_the_cost_is_unknown_not_zero(builder):
    assert builder.run("--mode", "weekly") == 0
    ((_, call),) = builder.usage.other_calls
    assert call.cost_usd is None
    assert builder.last_record()["ingestion"]["cost_usd"] is None


def test_a_usage_log_that_cannot_be_written_makes_the_run_partial(builder, monkeypatch):
    def broken(settings):
        raise RuntimeError("usage log unreachable")

    monkeypatch.setattr(cli, "_open_usage", broken)
    assert builder.run("--mode", "weekly") == 2
    assert builder.last_record()["usage_error"] == "usage log unreachable"
