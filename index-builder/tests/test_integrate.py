"""Integration behaviour: hashes in the store, skipping, dry runs, idempotence, failures."""

from __future__ import annotations

import pytest

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import FirestoreIndexWriter, FirestoreSettings
from owe_index.testing import FailingEmbedder, FakeEmbedder
from owe_index_builder.integrate import pipeline
from owe_index_builder.integrate.pipeline import content_hash, index_fingerprint, integrate
from owe_index_builder.integrate.sources import InputFailure, PageInput
from owe_index_builder.integrate.summary import EXIT_FAILED, EXIT_OK, EXIT_PARTIAL

from .conftest import SETTINGS

PAGE_A = PageInput("https://oregonstate.edu/a", "A", "alpha " * 50)
PAGE_B = PageInput("https://oregonstate.edu/b", "B", "bravo " * 30)


def run(pages, writer, embedder, chunker, **kwargs):
    return integrate(
        pages,
        source="crawl",
        embedder=embedder,
        writer=writer,
        chunker=chunker,
        workers=2,
        **kwargs,
    )


def test_first_run_indexes_every_page_and_stores_its_hash(client, writer, embedder, chunker):
    summary = run([PAGE_A, PAGE_B], writer, embedder, chunker)

    assert (summary.updated, summary.unchanged, summary.failed) == (2, 0, 0)
    assert summary.chunks_written == len(client.docs("osu-knowledge")) == 5
    assert summary.exit_code() == EXIT_OK

    states = writer.load_page_states()
    assert states[PAGE_A.url].content_hash == content_hash(PAGE_A.text)
    assert states[PAGE_A.url].index_fingerprint == index_fingerprint(embedder)


def test_hashes_persist_in_the_store_so_a_fresh_process_skips_unchanged_pages(
    client, writer, embedder, chunker
):
    run([PAGE_A, PAGE_B], writer, embedder, chunker)
    before = client.snapshot()

    # A new writer and embedder stand in for the next day's runner, which starts
    # with an empty disk. Only the store carries over.
    next_writer = FirestoreIndexWriter(SETTINGS, client=client)
    next_embedder = FakeEmbedder()
    writes_before = client.writes
    summary = run([PAGE_A, PAGE_B], next_writer, next_embedder, chunker)

    assert (summary.updated, summary.unchanged) == (0, 2)
    assert next_embedder.texts_embedded == 0
    assert client.writes == writes_before
    assert client.snapshot() == before
    assert summary.exit_code() == EXIT_OK


def test_only_the_changed_page_is_embedded_again(client, writer, embedder, chunker):
    run([PAGE_A, PAGE_B], writer, embedder, chunker)
    changed = PageInput(PAGE_A.url, "A", "alpha " * 10)  # shorter: 1 chunk instead of 3

    second = FakeEmbedder()
    summary = run([changed, PAGE_B], writer, second, chunker)

    assert (summary.updated, summary.unchanged) == (1, 1)
    assert (summary.chunks_written, summary.chunks_deleted) == (1, 2)
    assert second.texts_embedded == 1
    assert writer.load_page_states()[PAGE_A.url].content_hash == content_hash(changed.text)


def test_changing_embedding_or_chunking_settings_reindexes_unchanged_pages(
    writer, embedder, chunker, monkeypatch
):
    run([PAGE_A], writer, embedder, chunker)
    monkeypatch.setattr(pipeline, "CHUNK_SIZE", 256)

    summary = run([PAGE_A], writer, embedder, chunker)
    assert (summary.updated, summary.unchanged) == (1, 0)


def test_dry_run_embeds_nothing_writes_nothing_and_records_no_hashes(
    client, writer, embedder, chunker
):
    summary = integrate([PAGE_A, PAGE_B], source="crawl", chunker=chunker, dry_run=True)

    assert summary.dry_run and summary.would_update == 2 and summary.chunks_planned == 5
    assert summary.updated == 0 and summary.exit_code() == EXIT_OK
    assert client.writes == 0 and client.counts["read"] == 0

    # The real run afterwards still indexes both pages: the dry run skipped nothing.
    real = run([PAGE_A, PAGE_B], writer, embedder, chunker)
    assert real.updated == 2


def test_dry_run_does_not_disturb_existing_hashes(client, writer, embedder, chunker):
    run([PAGE_A], writer, embedder, chunker)
    before = client.snapshot()

    integrate(
        [PageInput(PAGE_A.url, "A", "entirely new text")],
        source="crawl", chunker=chunker, dry_run=True,
    )  # fmt: skip

    assert client.snapshot() == before


def test_running_twice_leaves_the_same_index(client, writer, embedder, chunker):
    run([PAGE_A, PAGE_B], writer, embedder, chunker)
    first = client.snapshot()
    # Force a full rewrite by clearing the stored hashes.
    for doc_id in list(client.docs("osu-knowledge-pages")):
        client.collection("osu-knowledge-pages").document(doc_id).delete()

    summary = run([PAGE_A, PAGE_B], writer, embedder, chunker)

    assert summary.updated == 2 and summary.chunks_deleted == 0
    assert client.snapshot() == first


def test_duplicate_urls_are_indexed_once(writer, embedder, chunker):
    summary = run([PAGE_A, PAGE_A], writer, embedder, chunker)
    assert summary.pages_total == 1 and summary.updated == 1


def test_an_embedding_failure_is_reported_and_the_page_is_retried_next_run(client, writer, chunker):
    summary = run([PAGE_A, PAGE_B], writer, FailingEmbedder(["bravo"]), chunker)

    assert (summary.updated, summary.failed) == (1, 1)
    assert [(f.url, f.stage) for f in summary.failures] == [(PAGE_B.url, "embed")]
    assert "simulated embedding outage" in summary.failures[0].error
    assert PAGE_B.url not in writer.load_page_states()
    assert summary.exit_code(max_failure_rate=0.5) == EXIT_PARTIAL
    assert summary.exit_code(max_failure_rate=0.1) == EXIT_FAILED

    retry = run([PAGE_A, PAGE_B], writer, FakeEmbedder(), chunker)
    assert (retry.updated, retry.unchanged, retry.failed) == (1, 1, 0)


def test_a_store_failure_is_reported_per_page(client, writer, embedder, chunker):
    client.fail_commits = True
    summary = run([PAGE_A, PAGE_B], writer, embedder, chunker)

    assert summary.failed == 2 and {f.stage for f in summary.failures} == {"store"}
    assert summary.exit_code() == EXIT_FAILED
    assert writer.load_page_states() == {}


def test_failures_while_loading_input_count_against_the_run(writer, embedder, chunker):
    summary = run(
        [PAGE_A],
        writer,
        embedder,
        chunker,
        input_failures=[InputFailure("https://oregonstate.edu/x", "fetch", "HTTP 503")],
    )
    assert (summary.pages_total, summary.updated, summary.failed) == (2, 1, 1)
    assert summary.exit_code(max_failure_rate=0.5) == EXIT_PARTIAL


def test_a_run_with_no_pages_is_a_failure_not_a_success(writer, embedder, chunker):
    summary = run([], writer, embedder, chunker)
    assert summary.pages_total == 0
    assert summary.exit_code() == EXIT_FAILED
    assert summary.status() == "failed"


def test_an_unreachable_store_aborts_instead_of_reembedding_everything(embedder, chunker):
    class DownWriter(FirestoreIndexWriter):
        def load_page_states(self):
            raise RuntimeError("store unreachable")

    from owe_index.stores.firestore_fake import FakeFirestoreClient

    writer = DownWriter(
        FirestoreSettings(project_id="p", dimension=EMBEDDING_DIMENSION),
        client=FakeFirestoreClient(),
    )
    with pytest.raises(RuntimeError, match="store unreachable"):
        run([PAGE_A], writer, embedder, chunker)
    assert embedder.texts_embedded == 0


def test_integrate_requires_a_store_unless_dry_run(chunker):
    with pytest.raises(ValueError):
        integrate([PAGE_A], source="crawl", chunker=chunker)


def test_summary_text_and_markdown_name_each_failure(writer, chunker):
    summary = run([PAGE_A, PAGE_B], writer, FailingEmbedder(["bravo"]), chunker)
    text = summary.to_text(max_failure_rate=0.5)
    markdown = summary.to_markdown(max_failure_rate=0.5)

    assert "PARTIAL" in text and PAGE_B.url in text and "[embed]" in text
    assert "partial" in markdown and PAGE_B.url in markdown
    record = summary.to_dict(max_failure_rate=0.5)
    assert record["status"] == "partial" and record["exit_code"] == EXIT_PARTIAL
    assert record["finished_at"] and record["failures"][0]["stage"] == "embed"


def test_the_live_index_fingerprint_is_unchanged():
    # Every page in the live Firestore index carries this exact string. If it
    # changed, the next run would treat every page as changed and re-embed the
    # whole site at the embedding service's price.
    from owe_index.embedders.genai import GenAIEmbedder

    assert index_fingerprint(GenAIEmbedder()) == "gemini-embedding-001/768/cl100k_base/512/64"
