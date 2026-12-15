"""The Firestore store classes, run against an in-memory client."""

from __future__ import annotations

import pytest

from owe_index import EmbeddingError, IndexReader, IndexWriter
from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import (
    FirestoreIndexReader,
    FirestoreIndexWriter,
    FirestoreSettings,
    chunk_doc_id,
    page_doc_id,
    url_id_prefix,
)
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder

SETTINGS = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)
URL = "https://oregonstate.edu/dining"
embedder = FakeEmbedder()


def _replace(writer, url, chunks, content_hash="h1", title="Dining"):
    return writer.replace_page(
        url=url,
        title=title,
        chunks=chunks,
        embeddings=embedder.embed_documents(chunks),
        content_hash=content_hash,
        index_fingerprint="fp",
    )


@pytest.fixture
def client():
    return FakeFirestoreClient()


@pytest.fixture
def writer(client):
    return FirestoreIndexWriter(SETTINGS, client=client)


def test_store_classes_satisfy_the_interfaces(client, writer):
    assert isinstance(writer, IndexWriter)
    assert isinstance(FirestoreIndexReader(SETTINGS, client=client), IndexReader)


def test_replace_page_writes_chunks_and_then_the_page_hash(client, writer):
    result = _replace(writer, URL, ["first chunk", "second chunk"])

    assert (result.written, result.deleted) == (2, 0)
    chunks = client.docs("osu-knowledge")
    assert set(chunks) == {chunk_doc_id(URL, 0), chunk_doc_id(URL, 1)}
    first = chunks[chunk_doc_id(URL, 0)]
    assert first["url"] == URL and first["title"] == "Dining" and first["text"] == "first chunk"
    assert first["chunk_index"] == 0 and first["url_hash"] == url_id_prefix(URL)
    assert len(list(first["embedding"])) == 768

    state = writer.load_page_states()[URL]
    assert (state.content_hash, state.index_fingerprint, state.chunk_count) == ("h1", "fp", 2)
    assert set(client.docs("osu-knowledge-pages")) == {page_doc_id(URL)}


def test_replacing_a_page_with_fewer_chunks_removes_the_leftovers(client, writer):
    _replace(writer, URL, ["a", "b", "c", "d"])
    result = _replace(writer, URL, ["a2", "b2"], content_hash="h2")

    assert (result.written, result.deleted) == (2, 2)
    assert set(client.docs("osu-knowledge")) == {chunk_doc_id(URL, 0), chunk_doc_id(URL, 1)}
    assert writer.load_page_states()[URL].content_hash == "h2"


def test_replace_page_is_idempotent(client, writer):
    _replace(writer, URL, ["a", "b", "c"])
    before = client.snapshot()
    result = _replace(writer, URL, ["a", "b", "c"])

    assert result.deleted == 0
    assert client.snapshot() == before


def test_other_pages_are_never_deleted(client, writer):
    other = "https://oregonstate.edu/housing"
    _replace(writer, other, ["housing one", "housing two", "housing three"])
    # A different page that happens to share the short ID prefix must survive too.
    client.collection("osu-knowledge").document("collide#9").set(
        {"url": "https://oregonstate.edu/elsewhere", "url_hash": url_id_prefix(URL), "text": "x"}
    )

    _replace(writer, URL, ["a", "b", "c"])
    _replace(writer, URL, ["a"], content_hash="h2")

    remaining = client.docs("osu-knowledge")
    assert "collide#9" in remaining
    assert {chunk_doc_id(other, i) for i in range(3)} <= set(remaining)
    assert chunk_doc_id(URL, 1) not in remaining


def test_large_pages_are_written_in_batches_firestore_accepts(client, writer):
    chunks = [f"chunk {i}" for i in range(1100)]
    assert _replace(writer, URL, chunks).written == 1100
    assert len(client.docs("osu-knowledge")) == 1100
    assert _replace(writer, URL, chunks[:10], content_hash="h2").deleted == 1090


def test_a_failed_write_records_no_hash_so_the_page_is_retried(client, writer):
    client.fail_commits = True
    with pytest.raises(RuntimeError, match="simulated Firestore outage"):
        _replace(writer, URL, ["a", "b"])
    assert writer.load_page_states() == {}


def test_writer_refuses_vectors_of_the_wrong_size(client, writer):
    with pytest.raises(EmbeddingError):
        writer.replace_page(
            url=URL, title="t", chunks=["a"], embeddings=[[0.1] * 10],
            content_hash="h", index_fingerprint="fp",
        )  # fmt: skip
    assert client.writes == 0


def test_record_run_stores_the_summary(client, writer):
    writer.record_run("run-1", {"status": "ok", "updated": 3})
    assert client.docs("osu-knowledge-runs") == {"run-1": {"status": "ok", "updated": 3}}


def test_reader_finds_the_nearest_chunk_and_writes_nothing(client, writer):
    _replace(writer, URL, ["The dining hall serves breakfast from seven until ten."])
    _replace(
        writer,
        "https://oregonstate.edu/parking",
        ["Parking permits are sold by zone each academic term."],
        title="Parking",
    )
    writes_before = client.writes

    reader = FirestoreIndexReader(SETTINGS, client=client)
    hits = reader.search(embedder.embed_query("When does the dining hall serve breakfast?"), 1)

    assert [(h.url, h.title) for h in hits] == [(URL, "Dining")]
    assert "breakfast" in hits[0].text
    assert client.writes == writes_before


def test_reader_exposes_no_way_to_write():
    public = {name for name in vars(FirestoreIndexReader) if not name.startswith("_")}
    assert public == {"search"}


def test_reader_refuses_a_query_of_the_wrong_size(client):
    reader = FirestoreIndexReader(SETTINGS, client=client)
    with pytest.raises(ValueError, match="requires 768"):
        reader.search([0.1] * 3072, 5)


def test_reader_ignores_page_state_and_run_documents(client, writer):
    # Hashes and run records live in their own collections, so a search over the
    # chunk collection can never return one of them.
    _replace(writer, URL, ["only chunk"])
    writer.record_run("run-1", {"status": "ok"})
    hits = FirestoreIndexReader(SETTINGS, client=client).search(embedder.embed_query("chunk"), 10)
    assert len(hits) == 1 and hits[0].text == "only chunk"
