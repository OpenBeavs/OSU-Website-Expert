"""The search tool: same results shape as before, through the shared index."""

from __future__ import annotations

import inspect

from owe_answering_engine import search
from owe_answering_engine.search import search_osu_knowledge

from .conftest import DINING_URL


def test_search_returns_the_original_result_shape(search_backend):
    result = search_osu_knowledge("When does the Beaver Bytes Cafe open?", top_k=1)

    assert result["status"] == "success"
    assert list(result["results"][0]) == ["text", "url", "title"]
    assert result["results"][0]["url"] == DINING_URL
    assert result["results"][0]["title"] == "Dining Hours"


def test_tool_signature_and_description_are_unchanged():
    # The model sees the tool's name, parameters, and docstring.
    signature = inspect.signature(search_osu_knowledge)
    assert list(signature.parameters) == ["query", "top_k"]
    assert signature.parameters["top_k"].default == 5
    assert search_osu_knowledge.__doc__.startswith("Search the OSU knowledge base")


def test_top_k_is_clamped_between_1_and_10(search_backend):
    assert len(search_osu_knowledge("cafe parking", top_k=0)["results"]) == 1
    assert len(search_osu_knowledge("cafe parking", top_k=99)["results"]) == 2


def test_empty_index_reports_no_results():
    from owe_index.embedders.genai import EMBEDDING_DIMENSION
    from owe_index.stores.firestore import FirestoreIndexReader, FirestoreSettings
    from owe_index.stores.firestore_fake import FakeFirestoreClient
    from owe_index.testing import FakeEmbedder

    search.configure(
        embedder=FakeEmbedder(),
        reader=FirestoreIndexReader(
            FirestoreSettings(project_id="p", dimension=EMBEDDING_DIMENSION),
            client=FakeFirestoreClient(),
        ),
    )
    try:
        result = search_osu_knowledge("anything")
    finally:
        search.configure(embedder=None, reader=None)
    assert result["status"] == "no_results" and "message" in result


def test_a_search_failure_is_returned_to_the_agent_not_raised(search_backend):
    class BrokenReader:
        def search(self, query_vector, top_k):
            raise RuntimeError("index unreachable")

    _, embedder = search_backend
    search.configure(embedder=embedder, reader=BrokenReader())
    result = search_osu_knowledge("anything")
    assert result == {
        "status": "error",
        "error_message": "Knowledge base search failed: index unreachable",
    }


def test_missing_configuration_is_reported_when_first_used_not_at_import(monkeypatch):
    # Importing the agent must not need credentials: the container has to start
    # and serve its card before any question arrives.
    monkeypatch.delenv("GCP_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    search.configure(embedder=None, reader=None)

    result = search_osu_knowledge("anything")
    assert result["status"] == "error"
    assert "GCP_PROJECT_ID" in result["error_message"]


def test_the_engine_never_touches_the_write_side_of_the_index():
    import owe_answering_engine.agent as agent_module

    for module in (search, agent_module):
        source = inspect.getsource(module)
        for forbidden in ("IndexWriter", "FirestoreIndexWriter", "replace_page", "record_run"):
            assert forbidden not in source, f"{module.__name__} refers to {forbidden}"
