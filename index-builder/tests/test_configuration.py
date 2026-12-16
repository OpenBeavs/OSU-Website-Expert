"""The configuration file's page cap reaches the crawler through the command line."""

from __future__ import annotations

import pytest

from owe_index_builder import cli
from owe_index_builder.scrape import crawler


@pytest.fixture
def crawl_caps(monkeypatch):
    """Run ``owe-index-builder crawl`` with the crawl itself replaced; return the cap it saw."""
    monkeypatch.setattr(crawler, "CRAWL_MAX_PAGES", 5000)  # restored after the test
    seen: list[int] = []

    def fake_crawl(**_):
        seen.append(crawler.CRAWL_MAX_PAGES)
        return {"https://oregonstate.edu/": {}}

    monkeypatch.setattr(crawler, "crawl", fake_crawl)
    return seen


def test_two_configurations_choose_different_page_caps_with_no_code_change(
    tmp_path, monkeypatch, crawl_caps
):
    # Issue #6's "done when", the page-cap half.
    for name, cap in (("small.toml", 200), ("large.toml", 10000)):
        path = tmp_path / name
        path.write_text(f"[page_selection]\npage_cap = {cap}\n", encoding="utf-8")
        monkeypatch.setenv("OWE_CONFIG", str(path))
        assert cli.main(["crawl", "--output", str(tmp_path / "out.json")]) == 0
    assert crawl_caps == [200, 10000]


def test_without_a_file_the_crawler_keeps_the_limit_from_the_environment(
    tmp_path, monkeypatch, crawl_caps
):
    # etl.yml sets CRAWL_MAX_PAGES and no configuration file; a manual run may ask for 50.
    monkeypatch.delenv("OWE_CONFIG", raising=False)
    monkeypatch.setattr(crawler, "CRAWL_MAX_PAGES", 50)
    assert cli.main(["crawl", "--output", str(tmp_path / "out.json")]) == 0
    assert crawl_caps == [50]


def test_run_applies_the_page_cap_too(tmp_path, monkeypatch, crawl_caps):
    path = tmp_path / "owe.toml"
    path.write_text("[page_selection]\npage_cap = 321\n", encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(path))
    monkeypatch.setattr(crawler, "crawl", lambda **_: crawl_caps.append(crawler.CRAWL_MAX_PAGES))
    assert cli.main(["run", "--dry-run"]) == 1  # the stand-in crawl captured no pages
    assert crawl_caps == [321]


@pytest.mark.parametrize("command", [["crawl"], ["run", "--dry-run"]])
def test_a_wrong_configuration_file_fails_before_any_page_is_requested(
    tmp_path, monkeypatch, crawl_caps, command, capsys
):
    path = tmp_path / "owe.toml"
    path.write_text("[page_selection]\npage_cpa = 10\n", encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(path))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert cli.main(command) == 1
    assert crawl_caps == []
