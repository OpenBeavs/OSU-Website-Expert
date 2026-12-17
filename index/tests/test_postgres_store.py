"""What the PostgreSQL store adds: whole pages, a rebuild beside the live index, one run at a time.

Design Brief, "Running at the same time". The tests that need a server are
skipped without ``OWE_TEST_DATABASE_URL`` (see ``conftest.py``).
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from owe_index import IndexMismatchError
from owe_index.stores.postgres import PostgresSettings, _vector
from owe_index.testing import FakeEmbedder

URL = "https://oregonstate.edu/dining"
embedder = FakeEmbedder()


def _replace(writer, url, chunks, content_hash="h1", title="Dining", using=embedder):
    return writer.replace_page(
        url=url,
        title=title,
        chunks=chunks,
        embeddings=using.embed_documents(chunks),
        content_hash=content_hash,
        index_fingerprint="fp",
    )


def _texts(reader, using=embedder) -> set[str]:
    return {hit.text for hit in reader.search(using.embed_query("chunk"), 10)}


# -- no server needed ----------------------------------------------------------


def test_settings_never_show_the_connection_string():
    settings = PostgresSettings(
        url="postgresql://owe:s3cret@db.example/owe", dimension=768, embedding_model="m"
    )
    assert "s3cret" not in repr(settings) and "s3cret" not in str(settings)
    assert str(settings) == "PostgreSQL schema owe"


@pytest.mark.parametrize("schema", ["Owe", "owe-index", "1owe", "owe; drop table x", ""])
def test_a_schema_name_that_is_not_a_plain_identifier_is_refused(schema):
    with pytest.raises(ValueError, match="Schema name"):
        PostgresSettings(url="u", dimension=768, embedding_model="m", schema=schema)


def test_vectors_are_sent_in_pgvector_text_form():
    assert _vector([1, 0.5, -2.25]) == "[1.0,0.5,-2.25]"


# -- one transaction per page --------------------------------------------------


def test_a_failed_write_leaves_the_old_page_whole_and_records_no_new_hash(postgres):
    writer, reader = postgres.writer(), postgres.reader()
    _replace(writer, URL, ["chunk a", "chunk b", "chunk c"])

    # PostgreSQL refuses a NUL byte in text. It is the second passage, so the
    # first has been written and the leftover deleted when the write fails.
    with pytest.raises(Exception, match="NUL"):
        _replace(writer, URL, ["chunk new", "chunk bad\x00"], content_hash="h2")

    assert _texts(reader) == {"chunk a", "chunk b", "chunk c"}
    state = writer.load_page_states()[URL]
    assert (state.content_hash, state.chunk_count) == ("h1", 3)


def test_a_question_asked_during_a_write_sees_the_page_whole(postgres):
    """The Answering Engine reads while the Index Builder writes, and never sees a mixture."""
    writer, reader = postgres.writer(), postgres.reader()
    old = ["old chunk one", "old chunk two", "old chunk three"]
    new = ["new chunk one", "new chunk two"]
    _replace(writer, URL, old)
    question = embedder.embed_query("chunk")
    seen: list[frozenset[str]] = []
    errors: list[BaseException] = []
    done = threading.Event()

    def ask():
        try:
            while not done.is_set():
                seen.append(frozenset(hit.text for hit in reader.search(question, 10)))
        except BaseException as exc:  # noqa: BLE001 - reported by the assertion below
            errors.append(exc)

    asker = threading.Thread(target=ask)
    asker.start()
    try:
        for round_ in range(12):
            _replace(writer, URL, new if round_ % 2 == 0 else old, content_hash=f"h{round_}")
    finally:
        done.set()
        asker.join(timeout=60)

    assert not errors, errors
    assert seen, "the reader never ran"
    assert set(seen) <= {frozenset(old), frozenset(new)}


def test_pages_written_in_parallel_do_not_disturb_each_other(postgres):
    # The Index Builder writes with ten workers by default.
    writer = postgres.writer()
    urls = [f"https://oregonstate.edu/page-{i}" for i in range(30)]
    failures: list[BaseException] = []

    def write(url):
        try:
            _replace(writer, url, [f"chunk one of {url}", f"chunk two of {url}"])
        except BaseException as exc:  # noqa: BLE001
            failures.append(exc)

    threads = [threading.Thread(target=write, args=(url,)) for url in urls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)

    assert not failures, failures
    states = writer.load_page_states()
    assert set(states) == set(urls)
    assert all(state.chunk_count == 2 for state in states.values())


# -- a rebuild beside the live index -------------------------------------------


def test_a_rebuild_is_written_beside_the_live_index_and_switched_in_at_once(postgres):
    old_reader = postgres.reader()
    live = postgres.writer()
    _replace(live, URL, ["old chunk"])

    # A new embedding model: another name and another vector size.
    new_embedder = FakeEmbedder(dimension=32)
    new_settings = postgres.with_embedder("new-model", 32)
    rebuild = postgres.writer(new_settings, rebuild=True)
    _replace(rebuild, URL, ["new chunk one", "new chunk two"], using=new_embedder)
    _replace(rebuild, "https://oregonstate.edu/new", ["new chunk three"], using=new_embedder)

    # Until the switch, questions are answered from the old index, untouched.
    assert _texts(old_reader) == {"old chunk"}
    assert set(live.load_page_states()) == {URL}
    assert len(rebuild.load_page_states()) == 2
    assert postgres.query("SELECT state FROM {schema}.indexes ORDER BY id") == [
        ("live",),
        ("building",),
    ]

    rebuild.switch_to_rebuilt()

    new_reader = postgres.reader(new_settings)
    assert _texts(new_reader, using=new_embedder) == {
        "new chunk one",
        "new chunk two",
        "new chunk three",
    }
    # The old index is gone: one index row, and only the new index's tables.
    assert postgres.query("SELECT state, embedding_model, dimension FROM {schema}.indexes") == [
        ("live", "new-model", 32)
    ]
    assert postgres.tables() == {"indexes", "runs", "question_log", "passages_2", "pages_2"}
    # A later refresh, configured for the new embedder, writes the index now live.
    refresh = postgres.writer(new_settings)
    _replace(refresh, URL, ["newer chunk"], content_hash="h3", using=new_embedder)
    assert "newer chunk" in _texts(new_reader, using=new_embedder)


def test_a_deployment_still_configured_for_the_old_embedder_is_refused(postgres):
    # Q6: the Answering Engine refuses to answer when its model differs from the index's.
    postgres.writer()
    new_settings = postgres.with_embedder("new-model", 32)
    rebuild = postgres.writer(new_settings, rebuild=True)
    _replace(rebuild, URL, ["new chunk"], using=FakeEmbedder(dimension=32))
    rebuild.switch_to_rebuilt()

    with pytest.raises(IndexMismatchError, match="built with new-model at 32"):
        postgres.reader().search(embedder.embed_query("chunk"), 5)
    with pytest.raises(IndexMismatchError, match="Rebuild the index"):
        postgres.writer()


def test_a_model_of_the_same_size_but_another_name_is_refused_too(postgres):
    postgres.writer()
    same_size = postgres.with_embedder("another-model", postgres.settings.dimension)
    with pytest.raises(IndexMismatchError):
        postgres.reader(same_size).search(embedder.embed_query("chunk"), 5)


def test_an_interrupted_rebuild_resumes_where_it_stopped(postgres):
    postgres.writer()
    new_settings = postgres.with_embedder("new-model", 32)
    first = postgres.writer(new_settings, rebuild=True)
    _replace(first, URL, ["new chunk"], using=FakeEmbedder(dimension=32))

    second = postgres.writer(new_settings, rebuild=True)
    assert set(second.load_page_states()) == {URL}
    assert len(postgres.query("SELECT 1 FROM {schema}.indexes")) == 2


def test_an_empty_rebuild_cannot_replace_the_live_index(postgres):
    live, reader = postgres.writer(), postgres.reader()
    _replace(live, URL, ["old chunk"])
    rebuild = postgres.writer(postgres.with_embedder("new-model", 32), rebuild=True)

    with pytest.raises(RuntimeError, match="holds no pages"):
        rebuild.switch_to_rebuilt()
    assert _texts(reader) == {"old chunk"}


def test_a_rebuild_can_be_discarded_and_the_live_index_stays(postgres):
    live, reader = postgres.writer(), postgres.reader()
    _replace(live, URL, ["old chunk"])
    rebuild = postgres.writer(postgres.with_embedder("new-model", 32), rebuild=True)
    _replace(rebuild, URL, ["new chunk"], using=FakeEmbedder(dimension=32))

    rebuild.discard_rebuild()

    assert _texts(reader) == {"old chunk"}
    assert postgres.query("SELECT state FROM {schema}.indexes") == [("live",)]
    assert postgres.tables() == {"indexes", "runs", "question_log", "passages_1", "pages_1"}


def test_only_a_rebuild_writer_can_switch_or_discard(postgres):
    live = postgres.writer()
    with pytest.raises(RuntimeError, match="rebuild=True"):
        live.switch_to_rebuilt()
    with pytest.raises(RuntimeError, match="rebuild=True"):
        live.discard_rebuild()


# -- one run at a time ---------------------------------------------------------


def test_a_second_run_finds_the_index_claimed(postgres):
    first, second = postgres.writer(), postgres.writer()

    assert first.begin_run() is True
    assert first.begin_run() is True  # the run that holds it still holds it
    assert second.begin_run() is False

    first.end_run()
    assert second.begin_run() is True
    assert first.begin_run() is False
    second.end_run()


def test_a_run_that_dies_releases_the_index(postgres):
    first, second = postgres.writer(), postgres.writer()
    assert first.begin_run() is True
    # The lock belongs to the run's connection. Closing it without unlocking is
    # what the server sees when the container is killed.
    first._run_lock.close()
    assert second.begin_run() is True
    second.end_run()


def test_a_rebuild_and_a_refresh_are_both_runs_and_exclude_each_other(postgres):
    refresh = postgres.writer()
    rebuild = postgres.writer(postgres.with_embedder("new-model", 32), rebuild=True)
    assert rebuild.begin_run() is True
    assert refresh.begin_run() is False
    rebuild.end_run()


def test_a_skipped_run_can_still_be_recorded(postgres):
    first, second = postgres.writer(), postgres.writer()
    assert first.begin_run() is True
    assert second.begin_run() is False
    second.record_run(
        "skipped-1", {"status": "skipped", "finished_at": "2026-12-01T06:00:00+00:00"}
    )
    assert [run["status"] for run in first.recent_runs()] == ["skipped"]
    first.end_run()


# -- the question log ----------------------------------------------------------


def test_questions_older_than_the_retention_are_deleted(postgres):
    postgres.writer()  # the Index Builder creates the schema
    log = postgres.question_log()
    now = datetime.now(UTC)
    log.add("asked 91 days ago", asked_at=now - timedelta(days=91))
    log.add("asked 89 days ago", asked_at=now - timedelta(days=89))
    log.add("asked just now")

    assert log.delete_older_than(90) == 1
    assert log.count() == 2
    assert postgres.query("SELECT question FROM {schema}.question_log ORDER BY asked_at") == [
        ("asked 89 days ago",),
        ("asked just now",),
    ]
    assert log.delete_older_than(90) == 0
