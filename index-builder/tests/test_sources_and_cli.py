"""Inputs and the command line: what CI actually runs, and how it exits."""

from __future__ import annotations

import json

import pytest

from owe_index_builder import cli
from owe_index_builder.integrate import sources
from owe_index_builder.integrate.sources import SourceError, load_crawl_output, load_seed_pages
from owe_index_builder.integrate.text import clean_and_extract
from owe_index_builder.testing import word_chunker

from .conftest import DINING, FIXTURE_SITE, HOME, SETTINGS, STUB, crawl_entry


@pytest.fixture
def offline_cli(monkeypatch, client, embedder):
    """Point the CLI at the in-memory store and embedder, and block the network."""
    from owe_index.firestore_store import FirestoreIndexWriter

    monkeypatch.setenv("GCP_PROJECT_ID", "test-project")
    monkeypatch.setenv("GOOGLE_API_KEY", "unused")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        cli, "_open_store", lambda settings: FirestoreIndexWriter(SETTINGS, client=client)
    )
    monkeypatch.setattr(cli, "GenAIEmbedder", lambda api_key: embedder)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )

    def no_network(url):
        raise AssertionError(f"test tried to fetch {url}")

    monkeypatch.setattr(sources, "fetch_page", no_network)
    return client


# -- sources -------------------------------------------------------------------


def test_clean_and_extract_drops_boilerplate():
    title, text = clean_and_extract((FIXTURE_SITE / "home.html").read_text(encoding="utf-8"))
    assert title == "Oregon State University"
    assert "public land grant research university" in text
    for boilerplate in ("Skip this navigation", "Banner text", "Copyright footer", "console.log"):
        assert boilerplate not in text


def test_crawl_output_supplies_text_without_refetching(crawl_output):
    path = crawl_output(
        {
            HOME: crawl_entry("home text " * 40, "Home"),
            DINING: crawl_entry("dining text " * 40, "Dining"),
            STUB: crawl_entry("short", "Stub", thin=True),
            "https://oregonstate.edu/blank": crawl_entry("   ", "Blank"),
        }
    )
    loaded = load_crawl_output(path)

    assert [p.url for p in loaded.pages] == [HOME, DINING, STUB]
    assert loaded.pages[1].title == "Dining" and loaded.pages[1].text.startswith("dining text")
    assert loaded.empty == 1
    assert loaded.crawl_metadata["summary"]["pages_crawled"] == 4

    assert [p.url for p in load_crawl_output(path, skip_thin=True).pages] == [HOME, DINING]


@pytest.mark.parametrize(
    "content, message",
    [
        (None, "not found"),
        ("{not json", "not readable JSON"),
        (json.dumps({"pages": {}}), "no 'urls' object"),
        (json.dumps({"urls": {}}), "lists no pages"),
    ],
)
def test_unusable_crawl_output_is_an_error(tmp_path, content, message):
    path = tmp_path / "discovered_urls.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(SourceError, match=message):
        load_crawl_output(path)


def test_seed_pages_are_fetched_and_a_failed_fetch_is_recorded(tmp_path):
    seeds = tmp_path / "seeds.txt"
    seeds.write_text(f"# comment\n{HOME}\n{DINING}\n", encoding="utf-8")

    def fetcher(url):
        if url == DINING:
            raise RuntimeError("HTTP 503")
        return (FIXTURE_SITE / "home.html").read_text(encoding="utf-8")

    loaded = load_seed_pages(seeds, fetcher=fetcher)
    assert [p.url for p in loaded.pages] == [HOME]
    assert [(f.url, f.stage, f.error) for f in loaded.failures] == [(DINING, "fetch", "HTTP 503")]


# -- command line --------------------------------------------------------------


def test_cli_integrates_the_crawl_output_not_the_seed_list(offline_cli, crawl_output, tmp_path):
    """The regression this restructure fixes: CI ran the pipeline without the
    crawl output, so only the one seed URL was ever refreshed."""
    path = crawl_output(
        {
            HOME: crawl_entry("home text " * 40, "Home"),
            DINING: crawl_entry("dining text " * 40, "Dining"),
            "https://oregonstate.edu/admissions": crawl_entry(
                "admissions text " * 40, "Admissions"
            ),
        }
    )
    summary_path = tmp_path / "summary.json"

    code = cli.main(
        ["integrate", "--source", "crawl", "--crawl-output", str(path), "--summary-json", str(summary_path)]
    )  # fmt: skip

    assert code == 0
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["source"] == "crawl" and summary["updated"] == 3 and summary["status"] == "ok"
    assert summary["crawl"]["pages_crawled"] == 3
    indexed = {doc["url"] for doc in offline_cli.docs("osu-knowledge").values()}
    assert indexed == {HOME, DINING, "https://oregonstate.edu/admissions"}

    # The run is recorded in the store for freshness checks.
    runs = list(offline_cli.docs("osu-knowledge-runs").values())
    assert len(runs) == 1 and runs[0]["status"] == "ok" and runs[0]["finished_at"]


def test_cli_dry_run_needs_no_credentials_and_changes_nothing(
    monkeypatch, crawl_output, client, capsys
):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("a dry run must not open the store or the embedder")

    monkeypatch.setattr(cli, "_open_store", forbidden)
    monkeypatch.setattr(cli, "GenAIEmbedder", forbidden)
    real_integrate = cli.integrate
    monkeypatch.setattr(
        cli, "integrate", lambda pages, **kw: real_integrate(pages, chunker=word_chunker(20), **kw)
    )
    path = crawl_output({HOME: crawl_entry("home text " * 40)})

    code = cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path), "--dry-run"])

    assert code == 0 and client.writes == 0
    out = capsys.readouterr().out
    assert (
        "dry run: nothing embedded, nothing written" in out
        and "Would index:       1 page(s)" in out
    )


def test_cli_seed_dry_run_does_not_touch_the_network(offline_cli, tmp_path, capsys):
    seeds = tmp_path / "seeds.txt"
    seeds.write_text(f"{HOME}\n", encoding="utf-8")

    code = cli.main(["integrate", "--source", "seeds", "--seeds", str(seeds), "--dry-run"])

    assert code == 0 and offline_cli.writes == 0
    assert "would fetch and integrate 1 seed URL(s)" in capsys.readouterr().out


def test_cli_exits_1_when_the_crawl_output_is_missing(offline_cli, tmp_path, capsys):
    code = cli.main(
        ["integrate", "--source", "crawl", "--crawl-output", str(tmp_path / "nope.json")]
    )
    assert code == 1
    assert "FAILED" in capsys.readouterr().out


def test_cli_exits_1_when_configuration_is_missing(monkeypatch, crawl_output, capsys):
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    path = crawl_output({HOME: crawl_entry("home text " * 40)})

    code = cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path)])

    assert code == 1
    assert "GCP_PROJECT_ID, GOOGLE_API_KEY" in capsys.readouterr().out


def test_cli_exit_codes_distinguish_partial_from_failed(
    offline_cli, crawl_output, monkeypatch, tmp_path
):
    from owe_index.testing import FailingEmbedder

    monkeypatch.setattr(cli, "GenAIEmbedder", lambda api_key: FailingEmbedder(["bravo"]))
    urls = {f"https://oregonstate.edu/p{i}": crawl_entry(f"alpha{i} " * 30) for i in range(9)}
    urls["https://oregonstate.edu/bad"] = crawl_entry("bravo " * 30)
    path = crawl_output(urls)
    step_summary = tmp_path / "step.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))

    # 1 of 10 failed: within the default 10% limit -> partial (2).
    assert cli.main(["integrate", "--source", "crawl", "--crawl-output", str(path)]) == 2
    assert "partial" in step_summary.read_text(encoding="utf-8")
    assert "https://oregonstate.edu/bad" in step_summary.read_text(encoding="utf-8")

    # Stricter limit -> failed (1). The nine good pages are now unchanged.
    args = [
        "integrate",
        "--source",
        "crawl",
        "--crawl-output",
        str(path),
        "--max-failure-rate",
        "0.05",
    ]
    assert cli.main(args) == 1

    statuses = sorted(run["status"] for run in offline_cli.docs("osu-knowledge-runs").values())
    assert statuses == ["failed", "partial"]


def test_cli_crawl_exits_1_when_nothing_was_captured(monkeypatch):
    from owe_index_builder.scrape import crawler

    monkeypatch.setattr(crawler, "crawl", lambda *a, **k: {})
    assert cli.main(["crawl"]) == 1


def _record_run(client, *, hours_ago: float, status: str = "ok"):
    from datetime import UTC, datetime, timedelta

    finished = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    client.collection("osu-knowledge-runs").document(f"run-{hours_ago}").set(
        {"finished_at": finished, "status": status, "source": "crawl", "updated": 1}
    )


def test_freshness_passes_when_a_run_finished_recently(offline_cli, capsys):
    _record_run(offline_cli, hours_ago=90)
    _record_run(offline_cli, hours_ago=5)
    writes = offline_cli.writes

    assert cli.main(["freshness"]) == 0
    assert "FRESH" in capsys.readouterr().out
    assert offline_cli.writes == writes  # the check only reads


def test_freshness_fails_when_the_last_run_is_too_old_or_missing(offline_cli, capsys):
    assert cli.main(["freshness"]) == 1
    assert "no record" in capsys.readouterr().out

    _record_run(offline_cli, hours_ago=40)
    assert cli.main(["freshness", "--max-age-hours", "36"]) == 1
    assert "STALE" in capsys.readouterr().out
    assert cli.main(["freshness", "--max-age-hours", "48"]) == 0


def test_freshness_fails_when_the_last_run_failed(offline_cli, capsys):
    _record_run(offline_cli, hours_ago=2, status="failed")
    assert cli.main(["freshness"]) == 1
    assert "UNHEALTHY" in capsys.readouterr().out

    _record_run(offline_cli, hours_ago=1, status="partial")
    assert cli.main(["freshness"]) == 0
    assert cli.main(["freshness", "--strict"]) == 1


@pytest.mark.network
def test_production_chunker_respects_the_token_limit():
    """Uses the real token table, which is downloaded on first use."""
    import tiktoken

    from owe_index_builder.integrate.text import CHUNK_SIZE, chunk_text

    chunks = chunk_text("Oregon State University is in Corvallis. " * 400)
    encoding = tiktoken.get_encoding("cl100k_base")
    assert len(chunks) > 1
    assert all(len(encoding.encode(chunk)) <= CHUNK_SIZE for chunk in chunks)
