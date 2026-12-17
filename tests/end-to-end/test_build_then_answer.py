"""Build an index from fixture pages, then answer from it.

This is the test that crosses the two deployables. It passes only if the
index builder and the answering engine agree on the embedding settings, the
document fields, and the collection, because the only thing they share here
is the store.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import FirestoreIndexReader, FirestoreIndexWriter, FirestoreSettings
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder
from owe_index_builder.integrate.pipeline import integrate
from owe_index_builder.integrate.sources import PageInput, load_crawl_output
from owe_index_builder.integrate.text import clean_and_extract
from owe_index_builder.testing import word_chunker

REPO = Path(__file__).resolve().parents[2]
SITE = REPO / "index-builder" / "tests" / "fixtures" / "site"
SETTINGS = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)

HOME = "https://oregonstate.edu/"
DINING = "https://dining.oregonstate.edu/hours"


@pytest.fixture
def store():
    return FakeFirestoreClient()


@pytest.fixture
def built_index(store, tmp_path):
    """Run the index builder over a crawl output made from the fixture pages."""
    urls = {}
    for url, name in [(HOME, "home.html"), (DINING, "dining.html")]:
        title, text = clean_and_extract((SITE / name).read_text(encoding="utf-8"))
        urls[url] = {"title": title, "text": text, "thin": False}
    crawl_output = tmp_path / "discovered_urls.json"
    crawl_output.write_text(json.dumps({"crawl_metadata": {}, "urls": urls}), encoding="utf-8")

    summary = integrate(
        load_crawl_output(crawl_output).pages,
        source="crawl",
        embedder=FakeEmbedder(),
        writer=FirestoreIndexWriter(SETTINGS, client=store),
        chunker=word_chunker(30),
    )
    assert summary.updated == 2 and summary.failed == 0
    return store


@pytest.fixture
def answering_engine(built_index):
    """The Answering Engine's Retrieve step, reading the index the builder wrote."""
    from owe_answering_engine.search import retrieve

    reader = FirestoreIndexReader(SETTINGS, client=built_index)
    return lambda question, top_k=5: retrieve(
        question, embedder=FakeEmbedder(), reader=reader, top_k=top_k
    )


def test_a_question_only_the_fixture_page_answers(answering_engine, built_index):
    writes_before = built_index.writes

    (hit,) = answering_engine("What time does the Beaver Bytes Cafe open?", top_k=1)

    assert hit.url == DINING
    assert hit.title == "Dining Hours | University Housing and Dining"
    assert "opens at 7:15" in hit.text
    assert built_index.writes == writes_before


def test_a_different_question_finds_the_other_page(answering_engine):
    (hit,) = answering_engine("Where is the public land grant research university?", top_k=1)
    assert hit.url == HOME


def test_an_updated_page_is_what_the_engine_answers_from_next(answering_engine, built_index):
    updated = (
        "The Beaver Bytes Cafe in Kelley Engineering Center now opens at 6:30 in the morning "
        "on weekdays."
    )
    integrate(
        [PageInput(url=DINING, title="Dining Hours", text=updated)],
        source="crawl",
        embedder=FakeEmbedder(),
        writer=FirestoreIndexWriter(SETTINGS, client=built_index),
        chunker=word_chunker(30),
    )

    texts = [hit.text for hit in answering_engine("Beaver Bytes Cafe opens", top_k=5)]
    assert any("6:30" in t for t in texts)
    assert not any("7:15" in t for t in texts)  # the old chunks are gone


def test_the_whole_sequence_answers_from_the_index_the_builder_wrote(built_index):
    """Index Builder, then Answering Engine, sharing only the store."""
    from decimal import Decimal

    from owe_answering_engine.pricing import Prices
    from owe_answering_engine.testing import ScriptedModel
    from owe_answering_engine.workflow import SCORE_INSTRUCTIONS, Answerer
    from owe_index.testing import MemoryUsageLog

    model = ScriptedModel(
        lambda request: "2" if request.system == SCORE_INSTRUCTIONS else "It opens at 7:15."
    )
    usage = MemoryUsageLog()
    answerer = Answerer(
        embedder=FakeEmbedder(),
        reader=FirestoreIndexReader(SETTINGS, client=built_index),
        model=model,
        usage=usage,
        prices=Prices(Decimal("0.40"), Decimal("0.10"), Decimal("1.60")),
        daily_budget_usd=250.0,
    )

    answer = answerer.answer("What time does the Beaver Bytes Cafe open?")

    assert answer.text.startswith("It opens at 7:15.\n\nSources:\n- ")
    assert DINING in answer.sources
    # The Model was given the passage the Index Builder wrote, as material.
    assert all("opens at 7:15" in request.user for request in model.requests)
    assert [q.outcome for q in usage.questions] == ["answered"]


def test_an_index_built_at_another_vector_size_cannot_be_searched_silently(store):
    """If the two sides ever disagreed on the vector size, the search must fail
    loudly instead of returning unrelated passages."""
    from owe_answering_engine.search import retrieve

    # Simulate a builder that embedded at a different size by writing directly.
    store.collection("osu-knowledge").document("x#0").set(
        {"url": HOME, "title": "t", "text": "t", "embedding": [0.1] * 3072}
    )
    reader = FirestoreIndexReader(SETTINGS, client=store)
    with pytest.raises(Exception):  # noqa: B017 - any loud failure will do
        retrieve("anything", embedder=FakeEmbedder(), reader=reader)
