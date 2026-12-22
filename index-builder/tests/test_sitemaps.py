"""Reading sitemaps: what they list, and which indexed pages they say changed."""

from __future__ import annotations

import gzip
from datetime import UTC, datetime

import pytest

from owe_index.schema import PageState
from owe_index_builder.integrate.removal import plan_removals
from owe_index_builder.integrate.sources import LoadedPages
from owe_index_builder.scrape import crawler, sitemaps

from .site import sitemap

HOST = "oregonstate.edu"
SINCE = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)


def read(files: dict[str, bytes], hosts=(HOST,)) -> tuple[sitemaps.Sitemaps, list[str]]:
    requested: list[str] = []

    def fetch(url: str) -> bytes | None:
        requested.append(url)
        return files.get(url)

    found = sitemaps.read_sitemaps(
        hosts,
        fetch=fetch,
        normalize=crawler.normalize_url,
        on_site=crawler.is_oregonstate_url,
        in_scope=crawler.is_oregonstate_url,
    )
    return found, requested


def index_of(*locations: str) -> bytes:
    listed = "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locations)
    return (
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{listed}</sitemapindex>'
    ).encode()


def test_a_host_s_sitemap_is_read_from_its_usual_address_when_robots_names_none():
    found, requested = read(
        {
            f"https://{HOST}/sitemap.xml": sitemap(
                {f"https://{HOST}/admissions/": "2026-12-20", f"https://{HOST}/about": ""}
            )
        }
    )
    assert requested == [f"https://{HOST}/robots.txt", f"https://{HOST}/sitemap.xml"]
    # Addresses are normalized as the crawler normalizes them, so they can be compared.
    assert found.entries == {
        f"https://{HOST}/admissions": "2026-12-20",
        f"https://{HOST}/about": "",
    }
    assert (found.hosts_checked, found.files_read, found.hosts_without) == (1, 1, [])


def test_robots_txt_names_the_sitemaps_and_an_index_is_followed_gzip_included():
    found, _ = read(
        {
            f"https://{HOST}/robots.txt": b"User-agent: *\nDisallow: /x\nSitemap: https://oregonstate.edu/all.xml\n",
            f"https://{HOST}/all.xml": index_of(
                f"https://{HOST}/part-1.xml", f"https://{HOST}/part-2.xml.gz"
            ),
            f"https://{HOST}/part-1.xml": sitemap({f"https://{HOST}/a": "2026-12-01"}),
            f"https://{HOST}/part-2.xml.gz": gzip.compress(sitemap({f"https://{HOST}/b": ""})),
        }
    )
    assert set(found.entries) == {f"https://{HOST}/a", f"https://{HOST}/b"}
    assert found.files_read == 3


def test_nothing_is_requested_from_another_site_and_its_pages_are_not_listed():
    found, requested = read(
        {
            f"https://{HOST}/robots.txt": b"Sitemap: https://elsewhere.example.com/sitemap.xml\n",
            "https://elsewhere.example.com/sitemap.xml": sitemap({f"https://{HOST}/planted": ""}),
            f"https://{HOST}/sitemap.xml": sitemap({"https://elsewhere.example.com/page": ""}),
        }
    )
    assert "https://elsewhere.example.com/sitemap.xml" not in requested
    assert found.entries == {} and found.hosts_without == [HOST]


def test_a_broken_sitemap_is_noted_and_the_rest_are_still_read():
    found, _ = read(
        {
            f"https://{HOST}/sitemap.xml": b"<urlset><url><loc>unclosed",
            "https://dining.oregonstate.edu/sitemap.xml": sitemap(
                {"https://dining.oregonstate.edu/hours": "2026-12-20"}
            ),
        },
        hosts=(HOST, "dining.oregonstate.edu"),
    )
    assert list(found.entries) == ["https://dining.oregonstate.edu/hours"]
    assert len(found.errors) == 1 and found.errors[0].startswith(f"https://{HOST}/sitemap.xml")
    assert found.hosts_without == [HOST]


def test_a_sitemap_that_names_itself_is_read_once():
    loop = f"https://{HOST}/sitemap.xml"
    _, requested = read({loop: index_of(loop, loop)})
    assert requested.count(loop) == 1


def test_an_entity_in_a_sitemap_is_not_expanded():
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE urlset [<!ENTITY a "https://oregonstate.edu/secret">]>'
        b"<urlset><url><loc>&a;</loc></url></urlset>"
    )
    found, _ = read({f"https://{HOST}/sitemap.xml": bomb})
    assert found.entries == {}


@pytest.mark.parametrize(
    ("lastmod", "changed"),
    [
        ("2026-12-21", True),
        ("2026-12-20", True),  # a date counts for its whole day
        ("2026-12-19", False),
        ("2026-12-20T09:00:00+00:00", True),
        ("2026-12-20T08:59:59Z", False),
        ("2026-12-20T02:30:00-08:00", True),  # 10:30 UTC
        ("2026-12-20T10:00:00", True),  # no zone: read as UTC
        ("", False),  # no date says nothing
        ("last Tuesday", False),
    ],
)
def test_which_sitemap_dates_say_a_page_changed(lastmod, changed):
    assert sitemaps.changed_since(lastmod, SINCE) is changed


def test_only_indexed_pages_are_chosen_and_only_by_a_date():
    found = sitemaps.Sitemaps(
        entries={
            f"https://{HOST}/changed": "2026-12-21",
            f"https://{HOST}/unchanged": "2026-01-01",
            f"https://{HOST}/undated": "",
            f"https://{HOST}/not-indexed": "2026-12-21",
        }
    )
    indexed = [f"https://{HOST}/{name}" for name in ("changed", "unchanged", "undated", "unlisted")]
    assert sitemaps.changed_pages(indexed, found, SINCE, normalize=crawler.normalize_url) == [
        f"https://{HOST}/changed"
    ]


# -- what a crawl says about the pages it did not fetch --------------------------


def state(url: str, missed: int = 0) -> PageState:
    return PageState(url=url, content_hash="h", index_fingerprint="fp", missed_sweeps=missed)


def test_a_page_on_a_domain_the_crawl_gave_up_on_is_not_counted_as_missed():
    blocked, quiet = "https://blocked.oregonstate.edu/a", "https://oregonstate.edu/unlinked"
    loaded = LoadedPages(
        crawl_failures={blocked: {"status_code": 403, "error": "HTTP 403"}},
    )
    plan = plan_removals(
        {blocked: state(blocked, 1), quiet: state(quiet, 1)},
        loaded,
        sweep=True,
        crawls_before_removal=2,
        blocked_domains=["blocked.oregonstate.edu"],
    )
    assert plan.remove == {quiet: "no link reaches it, 2 weekly crawl(s) in a row"}
    assert plan.missed == {}


def test_only_a_sweep_counts_misses_and_any_crawl_removes_what_it_found_gone():
    gone, unseen = "https://oregonstate.edu/gone", "https://oregonstate.edu/unseen"
    loaded = LoadedPages(crawl_failures={gone: {"status_code": 410, "error": "HTTP 410"}})
    plan = plan_removals(
        {gone: state(gone), unseen: state(unseen)}, loaded, sweep=False, crawls_before_removal=2
    )
    assert plan.remove == {gone: "HTTP 410"} and plan.missed == {}
