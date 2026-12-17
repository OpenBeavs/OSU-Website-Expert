"""One Index Builder run at a time, and each run's record names its settings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from owe_index.stores.firestore import FirestoreIndexWriter
from owe_index_builder import cli
from owe_index_builder.integrate.summary import RunSummary
from owe_index_builder.scrape import crawler
from owe_index_builder.testing import word_chunker

from .conftest import HOME, SETTINGS, crawl_entry

RUNS = "osu-knowledge-runs"


class ClaimableWriter(FirestoreIndexWriter):
    """A store that keeps count of claims, and can be held by another run."""

    held_by_another_run = False
    events: list[str]

    def begin_run(self) -> bool:
        self.events.append("begin")
        return not self.held_by_another_run

    def end_run(self) -> None:
        self.events.append("end")


@pytest.fixture
def index(monkeypatch, client, embedder):
    """Point the CLI at an in-memory store whose claim the test controls."""
    writer = ClaimableWriter(SETTINGS, client=client)
    writer.events = []
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("GOOGLE_API_KEY", "unused")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("OWE_CONFIG", raising=False)
    monkeypatch.setattr(cli, "_open_store", lambda settings: writer)
    monkeypatch.setattr(cli, "_open_embedder", lambda settings: embedder)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )
    return writer


@pytest.fixture
def one_page(crawl_output):
    return crawl_output({HOME: crawl_entry("home text " * 40, "Home")})


def _integrate(path) -> int:
    return cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path)])


def test_a_run_claims_the_index_and_gives_it_up(index, client, one_page):
    assert _integrate(one_page) == 0
    assert index.events == ["begin", "end"]
    (record,) = client.docs(RUNS).values()
    assert record["status"] == "ok" and record["skipped"] == ""


def test_a_run_that_finds_the_index_claimed_writes_nothing_and_is_recorded_as_skipped(
    index, client, one_page, capsys
):
    index.held_by_another_run = True

    assert _integrate(one_page) == 0

    assert client.docs("osu-knowledge") == {}  # no page was written
    assert index.events == ["begin"]  # and the other run's claim was not given up
    (record,) = client.docs(RUNS).values()
    assert record["status"] == "skipped"
    assert record["skipped"] == "a run is in progress"
    assert record["finished_at"] and record["exit_code"] == 0
    out = capsys.readouterr().out
    assert "Index builder run: SKIPPED" in out and "a run is in progress" in out


def test_the_index_is_given_up_when_the_run_fails(index, monkeypatch, one_page):
    def explode(pages, **kw):
        raise RuntimeError("store went away")

    monkeypatch.setattr(cli, "integrate", explode)
    assert _integrate(one_page) == 1
    assert index.events == ["begin", "end"]


def test_a_dry_run_claims_nothing(index, one_page):
    assert (
        cli.main(["integrate", "--source", "crawl", "--crawl-output", str(one_page), "--dry-run"])
        == 0
    )
    assert index.events == []


def test_run_claims_the_index_before_it_requests_any_page(index, client, monkeypatch, tmp_path):
    index.held_by_another_run = True
    crawled = []
    monkeypatch.setattr(crawler, "crawl", lambda **_: crawled.append(1))

    assert cli.main(["run"]) == 0

    assert crawled == []  # a skipped run sends nothing to oregonstate.edu
    assert [r["status"] for r in client.docs(RUNS).values()] == ["skipped"]


def test_run_holds_the_index_through_the_crawl_and_the_integration(
    index, client, monkeypatch, one_page
):
    def fake_crawl(**_):
        index.events.append("crawl")
        return {HOME: {}}

    monkeypatch.setattr(crawler, "crawl", fake_crawl)
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", one_page)
    real_integrate = cli.integrate

    def integrate(pages, **kw):
        index.events.append("integrate")
        return real_integrate(pages, **kw)

    monkeypatch.setattr(cli, "integrate", integrate)

    assert cli.main(["run"]) == 0
    assert index.events == ["begin", "crawl", "integrate", "end"]  # claimed once, held throughout


def test_run_gives_the_index_up_when_the_crawl_captures_nothing(index, monkeypatch):
    monkeypatch.setattr(crawler, "crawl", lambda **_: {})
    assert cli.main(["run"]) == 1
    assert index.events == ["begin", "end"]


def test_a_skipped_run_is_ok_whatever_else_the_summary_holds():
    summary = RunSummary(source="crawl", skipped="a run is in progress").finish()
    assert (summary.exit_code(), summary.status()) == (0, "skipped")
    assert summary.to_dict()["status"] == "skipped"
    assert "skipped" in summary.to_markdown()
    # An ordinary run with nothing to show for itself is still a failure.
    assert RunSummary(source="crawl").finish().exit_code() == 1


def test_freshness_passes_over_skipped_runs(index, client, capsys):
    def at(hours_ago: float) -> str:
        return (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()

    index.record_run(
        "full", {"status": "ok", "scope": "full", "updated": 500, "unchanged": 0,
                 "finished_at": at(5)},
    )  # fmt: skip
    index.record_run("skipped", {"status": "skipped", "finished_at": at(1)})

    assert cli.main(["freshness"]) == 0
    out = capsys.readouterr().out
    assert "JOB OK" in out and "KNOWLEDGE FRESH" in out and "skipped" not in out


def test_only_skipped_runs_is_the_same_as_no_runs(index, capsys):
    index.record_run("skipped", {"status": "skipped", "finished_at": datetime.now(UTC).isoformat()})
    assert cli.main(["freshness"]) == 1
    assert "no record of a finished index-builder run" in capsys.readouterr().out


# -- the settings a run ran under ----------------------------------------------


def test_a_run_record_names_the_settings_the_run_ran_under(
    index, client, monkeypatch, tmp_path, one_page
):
    config = tmp_path / "owe.toml"
    config.write_text("[page_selection]\npage_cap = 200\nmax_depth = 4\n", encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(config))

    assert _integrate(one_page) == 0

    (record,) = client.docs(RUNS).values()
    assert record["settings"]["source"] == str(config)
    assert record["settings"]["page_selection"]["page_cap"] == 200
    assert record["settings"]["page_selection"]["max_depth"] == 4
    assert record["settings"]["retrieval"]["rerank"] is False
    assert record["collection"] == "osu-knowledge"


def test_with_no_configuration_file_a_run_record_claims_no_settings(index, client, one_page):
    # The crawl then ran under the environment's limits, not the file's defaults.
    assert _integrate(one_page) == 0
    (record,) = client.docs(RUNS).values()
    assert record["settings"] == {}
