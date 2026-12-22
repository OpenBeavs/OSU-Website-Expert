"""What every store must do, run against each store through the shared interfaces.

Firestore runs against the in-memory client. PostgreSQL runs against a real
server with pgvector (see ``conftest.py``). These are the Firestore store's
tests, restated so that nothing in them names a store: a new store passes
them or is not a store.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from owe_index import EmbeddingError, IndexReader, IndexWriter
from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import (
    FirestoreIndexReader,
    FirestoreIndexWriter,
    FirestoreSettings,
)
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder

URL = "https://oregonstate.edu/dining"
OTHER = "https://oregonstate.edu/housing"
embedder = FakeEmbedder()


@pytest.fixture(params=["firestore", "postgres"])
def store(request):
    if request.param == "firestore":
        settings = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)
        client = FakeFirestoreClient()
        return SimpleNamespace(
            writer=FirestoreIndexWriter(settings, client=client),
            reader=FirestoreIndexReader(settings, client=client),
        )
    database = request.getfixturevalue("postgres")
    return SimpleNamespace(writer=database.writer(), reader=database.reader())


def _replace(writer, url, chunks, content_hash="h1", title="Dining"):
    return writer.replace_page(
        url=url,
        title=title,
        chunks=chunks,
        embeddings=embedder.embed_documents(chunks),
        content_hash=content_hash,
        index_fingerprint="fp",
    )


def _passages(reader, about: str = "chunk") -> set[tuple[str, str]]:
    """The (url, text) of each passage in a small index."""
    return {(hit.url, hit.text) for hit in reader.search(embedder.embed_query(about), 10)}


def test_store_classes_satisfy_the_interfaces(store):
    assert isinstance(store.writer, IndexWriter)
    assert isinstance(store.reader, IndexReader)


def test_replace_page_writes_the_passages_and_the_page_record(store):
    result = _replace(store.writer, URL, ["first chunk", "second chunk"])

    assert (result.written, result.deleted) == (2, 0)
    hits = store.reader.search(embedder.embed_query("first chunk"), 10)
    assert [(hit.url, hit.title, hit.text) for hit in hits] == [
        (URL, "Dining", "first chunk"),
        (URL, "Dining", "second chunk"),
    ]
    states = store.writer.load_page_states()
    assert set(states) == {URL}
    state = states[URL]
    assert (state.url, state.content_hash, state.index_fingerprint) == (URL, "h1", "fp")
    assert state.chunk_count == 2 and state.last_indexed


def test_replacing_a_page_with_fewer_chunks_removes_the_leftovers(store):
    _replace(store.writer, URL, ["chunk a", "chunk b", "chunk c", "chunk d"])
    result = _replace(store.writer, URL, ["chunk a2", "chunk b2"], content_hash="h2")

    assert (result.written, result.deleted) == (2, 2)
    assert _passages(store.reader) == {(URL, "chunk a2"), (URL, "chunk b2")}
    state = store.writer.load_page_states()[URL]
    assert (state.content_hash, state.chunk_count) == ("h2", 2)


def test_replace_page_is_idempotent(store):
    chunks = ["chunk a", "chunk b", "chunk c"]
    _replace(store.writer, URL, chunks)
    before = _passages(store.reader)
    result = _replace(store.writer, URL, chunks)

    assert (result.written, result.deleted) == (3, 0)
    assert _passages(store.reader) == before == {(URL, text) for text in chunks}
    assert set(store.writer.load_page_states()) == {URL}


def test_other_pages_are_never_deleted(store):
    housing = ["housing chunk one", "housing chunk two", "housing chunk three"]
    _replace(store.writer, OTHER, housing, title="Housing")

    _replace(store.writer, URL, ["chunk a", "chunk b", "chunk c"])
    _replace(store.writer, URL, ["chunk a"], content_hash="h2")

    assert _passages(store.reader) == {(OTHER, text) for text in housing} | {(URL, "chunk a")}
    states = store.writer.load_page_states()
    assert states[OTHER].chunk_count == 3 and states[URL].chunk_count == 1


def test_a_large_page_is_written_whole_and_shrinks_whole(store):
    chunks = [f"chunk {i}" for i in range(1100)]
    assert _replace(store.writer, URL, chunks).written == 1100
    assert store.writer.load_page_states()[URL].chunk_count == 1100

    result = _replace(store.writer, URL, chunks[:10], content_hash="h2")
    assert (result.written, result.deleted) == (10, 1090)
    assert _passages(store.reader) == {(URL, text) for text in chunks[:10]}


def test_writer_refuses_vectors_of_the_wrong_size(store):
    with pytest.raises(EmbeddingError):
        store.writer.replace_page(
            url=URL, title="t", chunks=["a"], embeddings=[[0.1] * 10],
            content_hash="h", index_fingerprint="fp",
        )  # fmt: skip
    assert store.writer.load_page_states() == {}
    assert _passages(store.reader) == set()


def test_record_run_stores_the_summary_and_recent_runs_returns_the_newest_first(store):
    summaries = {
        "run-1": {"status": "ok", "updated": 3, "finished_at": "2026-12-01T06:00:00+00:00"},
        "run-3": {"status": "failed", "finished_at": "2026-12-03T06:00:00+00:00"},
        "run-2": {
            "status": "partial",
            "finished_at": "2026-12-02T06:00:00+00:00",
            # A run record names the settings it ran under, tables within tables.
            "settings": {"page_selection": {"page_cap": 5000, "max_depth": None}},
            "failures": [{"url": URL, "stage": "embed", "error": "outage"}],
        },
    }
    for run_id, summary in summaries.items():
        store.writer.record_run(run_id, summary)

    runs = store.writer.recent_runs()
    assert runs == [summaries["run-3"], summaries["run-2"], summaries["run-1"]]
    assert store.writer.recent_runs(limit=1) == [summaries["run-3"]]


def test_recording_a_run_again_replaces_its_record(store):
    store.writer.record_run("run-1", {"status": "failed", "finished_at": "2026-12-01T06:00:00Z"})
    store.writer.record_run("run-1", {"status": "ok", "finished_at": "2026-12-01T07:00:00Z"})
    assert [run["status"] for run in store.writer.recent_runs()] == ["ok"]


def test_a_run_can_claim_the_index_and_give_it_up(store):
    assert store.writer.begin_run() is True
    store.writer.end_run()
    assert store.writer.begin_run() is True
    store.writer.end_run()
    store.writer.end_run()  # giving up an index that is not held is harmless


def test_reader_finds_the_nearest_passage(store):
    _replace(store.writer, URL, ["The dining hall serves breakfast from seven until ten."])
    _replace(
        store.writer,
        "https://oregonstate.edu/parking",
        ["Parking permits are sold by zone each academic term."],
        title="Parking",
    )
    states_before = store.writer.load_page_states()

    question = embedder.embed_query("When does the dining hall serve breakfast?")
    hits = store.reader.search(question, 1)

    assert [(h.url, h.title) for h in hits] == [(URL, "Dining")]
    assert "breakfast" in hits[0].text
    assert store.writer.load_page_states() == states_before


def test_reader_exposes_no_way_to_write(store):
    public = {name for name in vars(type(store.reader)) if not name.startswith("_")}
    assert public <= {"search", "close"}


def test_reader_refuses_a_query_of_the_wrong_size(store):
    with pytest.raises(ValueError, match="requires 768"):
        store.reader.search([0.1] * 3072, 5)


def test_reader_returns_nothing_from_an_empty_index(store):
    assert store.reader.search(embedder.embed_query("anything"), 5) == []


def test_reader_ignores_page_records_and_run_records(store):
    _replace(store.writer, URL, ["only chunk"])
    store.writer.record_run("run-1", {"status": "ok", "finished_at": "2026-12-01T06:00:00Z"})
    hits = store.reader.search(embedder.embed_query("chunk"), 10)
    assert len(hits) == 1 and hits[0].text == "only chunk"


# -- removing pages (Q12) ------------------------------------------------------


def test_remove_page_takes_the_passages_and_the_record_and_leaves_other_pages(store):
    _replace(store.writer, URL, ["dining chunk one", "dining chunk two"])
    _replace(store.writer, OTHER, ["housing chunk"], title="Housing")

    assert store.writer.remove_page(URL) == 2

    assert _passages(store.reader) == {(OTHER, "housing chunk")}
    assert set(store.writer.load_page_states()) == {OTHER}
    # Removing a page the index does not hold removes nothing and is no error.
    assert store.writer.remove_page(URL) == 0


def test_missed_sweeps_are_counted_per_page_and_cleared_when_the_page_is_replaced(store):
    _replace(store.writer, URL, ["dining chunk"])
    _replace(store.writer, OTHER, ["housing chunk"], title="Housing")
    assert store.writer.load_page_states()[URL].missed_sweeps == 0

    store.writer.set_missed_sweeps({URL: 1, "https://oregonstate.edu/not-indexed": 1})

    states = store.writer.load_page_states()
    assert states[URL].missed_sweeps == 1 and states[OTHER].missed_sweeps == 0
    assert set(states) == {URL, OTHER}  # a page the index does not hold is not created
    assert states[URL].content_hash == "h1"  # the rest of the record is kept

    _replace(store.writer, URL, ["dining chunk, rewritten"], content_hash="h2")
    assert store.writer.load_page_states()[URL].missed_sweeps == 0
