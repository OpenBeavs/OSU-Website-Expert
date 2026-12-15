"""A run's outcome must be the truth: failures stay failures, crawl losses count,
and only a full refresh makes the index fresh."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from owe_index.stores.firestore import FirestoreIndexWriter
from owe_index_builder import cli
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.summary import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_PARTIAL,
    RunSummary,
)
from owe_index_builder.testing import word_chunker

from .conftest import FIXTURE_SITE, HOME, SETTINGS, crawl_entry


@pytest.fixture
def offline_cli(monkeypatch, client, embedder):
    """Point the CLI at the in-memory store and embedder, and block the network."""
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("GOOGLE_API_KEY", "unused")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        cli, "_open_store", lambda settings: FirestoreIndexWriter(SETTINGS, client=client)
    )
    monkeypatch.setattr(cli, "_open_embedder", lambda settings: embedder)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )

    def no_network(url):
        raise AssertionError(f"test tried to fetch {url}")

    monkeypatch.setattr(sources, "fetch_page", no_network)
    return client


def pages(n: int) -> dict:
    return {f"https://oregonstate.edu/p{i}": crawl_entry(f"alpha{i} " * 30) for i in range(n)}


def integrate_cli(path, tmp_path, *extra) -> tuple[int, dict]:
    summary_path = tmp_path / "summary.json"
    code = cli.main(
        ["integrate", "--source", "crawl", "--crawl-output", str(path),
         "--summary-json", str(summary_path), *extra]
    )  # fmt: skip
    return code, json.loads(summary_path.read_text(encoding="utf-8"))


def only_run(client) -> dict:
    runs = list(client.docs("osu-knowledge-runs").values())
    assert len(runs) == 1
    return runs[0]


# -- a failed run stays failed (review finding 2) --------------------------------


def test_total_failure_is_not_softened_when_the_run_also_cannot_be_recorded(
    offline_cli, crawl_output, tmp_path, monkeypatch, capsys
):
    offline_cli.fail_commits = True  # every page write fails

    def cannot_record(self, run_id, summary):
        raise RuntimeError("runs collection unavailable")

    monkeypatch.setattr(FirestoreIndexWriter, "record_run", cannot_record)

    code, summary = integrate_cli(crawl_output(pages(3)), tmp_path)

    assert code == EXIT_FAILED
    assert summary["status"] == "failed" and summary["exit_code"] == EXIT_FAILED
    assert summary["record_error"] == "runs collection unavailable"
    out = capsys.readouterr().out
    assert "Index builder run: FAILED" in out and "Run not recorded" in out


def test_an_unrecorded_but_otherwise_clean_run_is_partial_and_says_why(
    offline_cli, crawl_output, tmp_path, monkeypatch, capsys
):
    def cannot_record(self, run_id, summary):
        raise RuntimeError("runs collection unavailable")

    monkeypatch.setattr(FirestoreIndexWriter, "record_run", cannot_record)

    code, summary = integrate_cli(crawl_output(pages(3)), tmp_path)

    assert code == EXIT_PARTIAL
    assert summary["status"] == "partial" and summary["updated"] == 3
    assert any("could not be recorded" in problem for problem in summary["problems"])
    assert "Index builder run: PARTIAL" in capsys.readouterr().out


@pytest.mark.parametrize(
    "failed, expected",
    [(0, EXIT_PARTIAL), (1, EXIT_PARTIAL), (5, EXIT_FAILED)],
)
def test_the_reported_status_and_the_exit_code_never_disagree(failed, expected):
    summary = RunSummary(source="crawl", pages_total=10, updated=10 - failed, failed=failed)
    summary.record_error = "boom"
    assert summary.exit_code() == expected
    assert summary.to_dict()["exit_code"] == expected
    label = {EXIT_PARTIAL: "PARTIAL", EXIT_FAILED: "FAILED"}[expected]
    assert f"Index builder run: {label}" in summary.to_text()


# -- crawl failures count (review finding 3) -------------------------------------


def test_a_crawl_that_lost_most_of_the_site_fails_the_run(
    offline_cli, crawl_output, tmp_path, capsys
):
    path = crawl_output(pages(1), summary={"pages_crawled": 1, "pages_failed": 99})

    code, summary = integrate_cli(path, tmp_path)

    assert code == EXIT_FAILED
    assert summary["status"] == "failed"
    assert summary["crawl_failed"] == 99 and summary["failure_rate"] == 0.99
    assert only_run(offline_cli)["status"] == "failed"
    out = capsys.readouterr().out
    assert "Index builder run: FAILED" in out and "Failed in crawl:" in out


def test_a_few_crawl_failures_make_the_run_partial_not_ok(offline_cli, crawl_output, tmp_path):
    path = crawl_output(pages(19), summary={"pages_crawled": 19, "pages_failed": 1})

    code, summary = integrate_cli(path, tmp_path)

    assert code == EXIT_PARTIAL
    assert summary["updated"] == 19 and summary["failure_rate"] == 0.05
    assert "the crawl could not fetch 1 page(s)" in summary["problems"]


def test_crawl_and_integration_failures_are_counted_together(
    offline_cli, crawl_output, tmp_path, monkeypatch
):
    from owe_index.testing import FailingEmbedder

    monkeypatch.setattr(cli, "_open_embedder", lambda settings: FailingEmbedder(["bravo"]))
    urls = pages(16)
    urls["https://oregonstate.edu/bad"] = crawl_entry("bravo " * 30)
    # 1 of 17 failed in integration (5.9%) and 2 more in the crawl: 3 of 19 = 15.8%.
    path = crawl_output(urls, summary={"pages_crawled": 17, "pages_failed": 2})

    code, summary = integrate_cli(path, tmp_path)

    assert code == EXIT_FAILED
    assert (summary["failed"], summary["crawl_failed"]) == (1, 2)
    assert summary["failure_rate"] == round(3 / 19, 4)


def test_a_domain_the_crawl_gave_up_on_is_reported_even_with_no_failed_pages(
    offline_cli, crawl_output, tmp_path
):
    path = crawl_output(
        pages(5),
        summary={
            "pages_crawled": 5,
            "pages_failed": 0,
            "domains_circuit_broken": ["catalog.oregonstate.edu"],
        },
    )

    code, summary = integrate_cli(path, tmp_path)

    assert code == EXIT_PARTIAL
    assert summary["crawl_domains_blocked"] == ["catalog.oregonstate.edu"]
    assert any("catalog.oregonstate.edu" in problem for problem in summary["problems"])


def test_a_clean_crawl_and_integration_is_ok(offline_cli, crawl_output, tmp_path):
    code, summary = integrate_cli(crawl_output(pages(4)), tmp_path)
    assert code == EXIT_OK and summary["status"] == "ok" and summary["problems"] == []


def test_dry_run_reports_crawl_failures_too(crawl_output, tmp_path, monkeypatch, client):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )
    path = crawl_output(pages(1), summary={"pages_crawled": 1, "pages_failed": 99})

    code, summary = integrate_cli(path, tmp_path, "--dry-run")

    assert code == EXIT_FAILED and summary["dry_run"] is True and client.writes == 0


# -- run scope (review finding 4) -------------------------------------------------


def test_a_crawl_at_full_limits_is_recorded_as_a_full_refresh(offline_cli, crawl_output, tmp_path):
    integrate_cli(crawl_output(pages(3)), tmp_path)
    assert only_run(offline_cli)["scope"] == "full"


@pytest.mark.parametrize(
    "config", [{"max_pages": 50, "max_depth": 3}, {"max_pages": 5000, "max_depth": 1}, {}]
)
def test_a_reduced_crawl_is_recorded_as_limited(offline_cli, crawl_output, tmp_path, config):
    integrate_cli(crawl_output(pages(3), config=config), tmp_path)
    assert only_run(offline_cli)["scope"] == "limited"


def test_the_limited_flag_marks_a_trial(offline_cli, crawl_output, tmp_path):
    integrate_cli(crawl_output(pages(3)), tmp_path, "--limited")
    assert only_run(offline_cli)["scope"] == "limited"


def test_a_seed_only_run_is_recorded_as_seeds(offline_cli, tmp_path, monkeypatch):
    seeds = tmp_path / "seeds.txt"
    seeds.write_text(f"{HOME}\n", encoding="utf-8")
    monkeypatch.setattr(
        sources, "fetch_page", lambda url: (FIXTURE_SITE / "home.html").read_text(encoding="utf-8")
    )
    # load_seed_pages binds its default fetcher at definition time; pass through the module.
    monkeypatch.setattr(
        sources,
        "load_seed_pages",
        lambda path, _real=sources.load_seed_pages: _real(path, fetcher=sources.fetch_page),
    )

    assert cli.main(["integrate", "--source", "seeds", "--seeds", str(seeds)]) == EXIT_OK
    run = only_run(offline_cli)
    assert run["scope"] == "seeds" and run["source"] == "seeds" and run["updated"] == 1


def test_a_crawl_cut_short_by_the_operator_is_limited(
    offline_cli, crawl_output, tmp_path, monkeypatch
):
    from owe_index_builder.scrape import crawler

    path = crawl_output(pages(3), completed=False)

    def fake_crawl(controller=None, **kwargs):
        controller.embed_requested.set()
        controller.stop_requested.set()
        return {"https://oregonstate.edu/p0": {}}

    monkeypatch.setattr(crawler, "crawl", fake_crawl)
    monkeypatch.setattr(crawler, "DISCOVERED_URLS_FILE", path)

    assert cli.main(["run"]) == EXIT_OK
    assert only_run(offline_cli)["scope"] == "limited"


# -- freshness: job activity is not knowledge freshness (review finding 4) --------


def record(client, *, hours_ago, scope, status="ok", updated=500, unchanged=0):
    finished = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    client.collection("osu-knowledge-runs").document(f"run-{scope}-{hours_ago}").set(
        {
            "finished_at": finished,
            "status": status,
            "scope": scope,
            "source": "seeds" if scope == "seeds" else "crawl",
            "updated": updated,
            "unchanged": unchanged,
            "failed": 0,
            "crawl_failed": 0,
        }
    )


def test_a_recent_seed_only_run_does_not_make_the_index_fresh(offline_cli, capsys):
    record(offline_cli, hours_ago=24 * 270, scope="full")  # the last real refresh: months ago
    for day in range(5):
        record(offline_cli, hours_ago=2 + 24 * day, scope="seeds", updated=1)

    assert cli.main(["freshness"]) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "JOB OK" in out  # the job is alive...
    assert "KNOWLEDGE STALE: last full refresh" in out  # ...but the content is not fresh


def test_seed_only_history_with_no_full_refresh_at_all_is_stale(offline_cli, capsys):
    record(offline_cli, hours_ago=2, scope="seeds", updated=1)

    assert cli.main(["freshness"]) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "JOB OK" in out and "KNOWLEDGE STALE: none of the last 1 run(s)" in out


def test_a_limited_trial_does_not_make_the_index_fresh(offline_cli, capsys):
    record(offline_cli, hours_ago=1, scope="limited", updated=50)

    assert cli.main(["freshness"]) == EXIT_FAILED
    assert "KNOWLEDGE STALE" in capsys.readouterr().out


def test_a_recent_full_refresh_is_fresh_and_the_check_only_reads(offline_cli, capsys):
    record(offline_cli, hours_ago=90, scope="full")
    record(offline_cli, hours_ago=5, scope="full", updated=12, unchanged=3200)
    writes = offline_cli.writes

    assert cli.main(["freshness"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "JOB OK" in out and "KNOWLEDGE FRESH" in out
    assert offline_cli.writes == writes


def test_a_full_refresh_followed_by_seed_runs_stays_fresh_until_it_ages_out(offline_cli, capsys):
    record(offline_cli, hours_ago=30, scope="full")
    record(offline_cli, hours_ago=2, scope="seeds", updated=1)
    assert cli.main(["freshness"]) == EXIT_OK

    assert cli.main(["freshness", "--max-age-hours", "24"]) == EXIT_FAILED
    assert "KNOWLEDGE STALE: last full refresh" in capsys.readouterr().out


def test_a_full_run_that_covered_almost_nothing_is_not_a_refresh(offline_cli, capsys):
    record(offline_cli, hours_ago=2, scope="full", updated=3)

    assert cli.main(["freshness"]) == EXIT_FAILED
    assert "at least 100 page(s)" in capsys.readouterr().out
    assert cli.main(["freshness", "--min-pages", "3"]) == EXIT_OK


def test_a_failed_full_run_is_neither_healthy_nor_a_refresh(offline_cli, capsys):
    record(offline_cli, hours_ago=30, scope="full")
    record(offline_cli, hours_ago=2, scope="full", status="failed")

    assert cli.main(["freshness"]) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "JOB UNHEALTHY" in out and "KNOWLEDGE FRESH" in out  # yesterday's refresh still counts


def test_strict_mode_does_not_accept_a_partial_run(offline_cli):
    record(offline_cli, hours_ago=2, scope="full", status="partial")
    assert cli.main(["freshness"]) == EXIT_OK
    assert cli.main(["freshness", "--strict"]) == EXIT_FAILED


def test_no_runs_or_only_old_runs_is_stale(offline_cli, capsys):
    assert cli.main(["freshness"]) == EXIT_FAILED
    assert "no record" in capsys.readouterr().out

    record(offline_cli, hours_ago=40, scope="full")
    assert cli.main(["freshness"]) == EXIT_FAILED
    out = capsys.readouterr().out
    assert "JOB STALE" in out and "KNOWLEDGE STALE" in out
    assert cli.main(["freshness", "--max-age-hours", "48"]) == EXIT_OK


def test_an_unreadable_store_is_reported_as_stale(monkeypatch, capsys):
    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")

    def down(settings):
        raise RuntimeError("store unreachable")

    monkeypatch.setattr(cli, "_open_store", down)
    assert cli.main(["freshness"]) == EXIT_FAILED
    assert "could not read run records" in capsys.readouterr().out
