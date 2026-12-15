"""A shared embedder must keep one SDK client when ingestion workers start together."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import sleep
from types import SimpleNamespace

from google import genai

from owe_index.embedders.genai import GenAIEmbedder


def test_concurrent_first_embedding_calls_share_one_client(monkeypatch):
    start = Barrier(8)
    clients = []

    def new_client(*, api_key):
        # SDK construction can yield while transports initialize. Force that
        # overlap so duplicate clients are caught without real credentials.
        sleep(0.05)
        client = SimpleNamespace(
            models=SimpleNamespace(
                embed_content=lambda **kwargs: SimpleNamespace(
                    embeddings=[SimpleNamespace(values=[0.1] * 768)]
                )
            )
        )
        clients.append(client)
        return client

    monkeypatch.setattr(genai, "Client", new_client)
    embedder = GenAIEmbedder(api_key="mock")

    def embed(_):
        start.wait(timeout=5)
        return embedder.embed_query("fixture question")

    with ThreadPoolExecutor(max_workers=8) as pool:
        vectors = list(pool.map(embed, range(8)))

    assert len(clients) == 1
    assert len(vectors) == 8
    assert all(len(vector) == 768 for vector in vectors)
