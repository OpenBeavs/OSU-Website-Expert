"""The configuration file's page cap reaches the crawler through the command line."""

from __future__ import annotations

import json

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


@pytest.mark.parametrize("source", ["seeds", "crawl"])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("content", [None, "[page_selection", "[page_selection]\npage_cpa = 10\n"])
def test_integrate_rejects_bad_configuration_before_loading_pages(
    tmp_path, monkeypatch, source, dry_run, content
):
    """Configuration errors fail even dry runs, before input, network, or clients."""
    path = tmp_path / "owe.toml"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(path))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("invalid configuration reached page loading or a service client")

    for name in ("load_crawl_output", "load_seed_pages", "read_url_list"):
        monkeypatch.setattr(cli.sources, name, forbidden)
    monkeypatch.setattr(cli, "_open_store", forbidden)
    monkeypatch.setattr(cli, "_open_embedder", forbidden)
    summary = tmp_path / "summary.json"
    command = ["integrate", "--source", source, "--summary-json", str(summary)]
    if dry_run:
        command.append("--dry-run")
    assert cli.main(command) == 1
    record = json.loads(summary.read_text(encoding="utf-8"))
    assert record["fatal_error"]
    assert str(path) in record["fatal_error"]


@pytest.mark.parametrize("source", ["seeds", "crawl"])
def test_valid_configuration_dry_run_needs_no_credentials_or_clients(
    tmp_path, monkeypatch, source, crawl_output
):
    """Checking the file must not turn a dry run into an authenticated operation."""
    from owe_index_builder.testing import word_chunker

    path = tmp_path / "owe.toml"
    path.write_text("[page_selection]\npage_cap = 200\n", encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(path))
    for name in ("GCP_PROJECT_ID", "GOOGLE_API_KEY", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("dry run tried to fetch a page, require credentials, or open a client")

    monkeypatch.setattr(cli.IndexSettings, "from_env", forbidden)
    monkeypatch.setattr(cli.sources, "fetch_page", forbidden)
    monkeypatch.setattr(cli, "_open_store", forbidden)
    monkeypatch.setattr(cli, "_open_embedder", forbidden)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )
    if source == "seeds":
        seeds = tmp_path / "seeds.txt"
        seeds.write_text("https://oregonstate.edu/\n", encoding="utf-8")
        inputs = ["--seeds", str(seeds)]
    else:
        output = crawl_output(
            {"https://oregonstate.edu/": {"title": "Home", "text": "OSU information " * 40}}
        )
        inputs = ["--crawl-output", str(output)]
    assert cli.main(["integrate", "--source", source, "--dry-run", *inputs]) == 0
