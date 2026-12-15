"""The index contract: embedding settings, Firestore document shape, and settings loading."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from owe_index import ConfigError, Embedder, EmbeddingError, IndexSettings
from owe_index.embedders import genai
from owe_index.embedders.genai import GenAIEmbedder
from owe_index.stores import firestore
from owe_index.stores.firestore import (
    CHUNK_FIELDS,
    FirestoreIndexReader,
    FirestoreIndexWriter,
    chunk_doc_id,
    chunk_document,
    page_doc_id,
)

URL = "https://oregonstate.edu/admissions"


def test_embedding_settings_match_the_live_index():
    # The live Firestore vector index on `embedding` is 768-dimensional and was
    # built with gemini-embedding-001. Changing either value here without
    # rebuilding the index makes every search return wrong passages.
    assert genai.EMBEDDING_MODEL == "gemini-embedding-001"
    assert genai.EMBEDDING_DIMENSION == 768
    assert firestore.DISTANCE_MEASURE == "COSINE"
    assert firestore.DEFAULT_COLLECTION == "osu-knowledge"
    embedder = GenAIEmbedder()
    assert isinstance(embedder, Embedder)
    assert (embedder.model, embedder.dimension) == ("gemini-embedding-001", 768)


def test_chunk_ids_are_unchanged_from_the_original_pipeline():
    prefix = hashlib.md5(URL.encode()).hexdigest()[:12]
    assert chunk_doc_id(URL, 0) == f"{prefix}#0"
    assert chunk_doc_id(URL, 7) == f"{prefix}#7"
    assert len(page_doc_id(URL)) == 64


def test_chunk_document_has_exactly_the_original_fields():
    doc = chunk_document(
        url=URL,
        title="Admissions",
        text="Apply by...",
        chunk_index=2,
        embedding=[0.0],
        last_crawled="t",
    )
    assert tuple(doc) == CHUNK_FIELDS
    assert set(doc) == {
        "url", "title", "text", "last_crawled", "url_hash", "chunk_index", "embedding",
    }  # fmt: skip
    assert doc["url_hash"] == hashlib.md5(URL.encode()).hexdigest()[:12]


def test_settings_defaults_and_overrides():
    settings = IndexSettings.from_env({"GCP_PROJECT_ID": "p", "GOOGLE_API_KEY": "k"})
    assert settings.store.collection == "osu-knowledge"
    assert settings.store.pages_collection == "osu-knowledge-pages"
    assert settings.store.runs_collection == "osu-knowledge-runs"
    assert settings.store.dimension == 768

    custom = IndexSettings.from_env(
        {"GCP_PROJECT_ID": "p", "GOOGLE_API_KEY": "k", "FIRESTORE_COLLECTION": "test-knowledge"}
    )
    assert custom.store.pages_collection == "test-knowledge-pages"


def test_settings_name_every_missing_variable():
    with pytest.raises(ConfigError, match="GCP_PROJECT_ID, GOOGLE_API_KEY"):
        IndexSettings.from_env({})
    # A reader that needs no embedding key can say so.
    assert IndexSettings.from_env({"GCP_PROJECT_ID": "p"}, require_api_key=False).api_key == ""


class _FakeGenAIClient:
    def __init__(self, dimension: int = 768) -> None:
        self.calls: list[dict] = []
        self.dimension = dimension
        self.models = self

    def embed_content(self, *, model, contents, config):
        self.calls.append({"model": model, "n": len(contents), "config": config})
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.1] * self.dimension) for _ in contents]
        )


def test_embedder_uses_the_index_model_and_size_for_pages_and_questions():
    client = _FakeGenAIClient()
    embedder = GenAIEmbedder(client=client)

    assert len(embedder.embed_documents(["a", "b", "c"])) == 3
    assert len(embedder.embed_query("question")) == 768

    for call in client.calls:
        assert call["model"] == "gemini-embedding-001"
        assert call["config"] == {"output_dimensionality": 768}


def test_embedder_batches_at_the_service_limit():
    client = _FakeGenAIClient()
    vectors = GenAIEmbedder(client=client).embed_documents([f"t{i}" for i in range(250)])
    assert len(vectors) == 250
    assert [c["n"] for c in client.calls] == [100, 100, 50]


def test_embedder_refuses_vectors_of_the_wrong_size():
    with pytest.raises(EmbeddingError, match="requires 768"):
        GenAIEmbedder(client=_FakeGenAIClient(dimension=3072)).embed_query("question")


def test_settings_choose_the_store_and_embedder():
    settings = IndexSettings.from_env({"GCP_PROJECT_ID": "p", "GOOGLE_API_KEY": "k"})
    assert isinstance(settings.embedder(), GenAIEmbedder)
    assert type(settings.reader()) is FirestoreIndexReader
    assert FirestoreIndexWriter.__name__ == "FirestoreIndexWriter"  # writer() opens a live client
