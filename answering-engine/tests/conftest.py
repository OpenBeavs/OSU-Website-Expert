from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from owe_index import IndexSettings
from owe_index.firestore_store import FirestoreIndexReader, FirestoreIndexWriter
from owe_index.testing import FakeEmbedder, FakeFirestoreClient

ENGINE_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ENGINE_ROOT / "agents"
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = IndexSettings(project_id="test-project", api_key="unused")

DINING_URL = "https://dining.oregonstate.edu/hours"
ANSWER = f"Beaver Bytes Cafe opens at 7:15 am on weekdays. {DINING_URL}"


class ScriptedLlm(BaseLlm):
    """Stands in for Gemini: calls the search tool once, then answers from its result.

    No request leaves the machine. ``requests`` records what the agent sent.
    """

    model: str = "scripted-test-model"
    requests: list[LlmRequest] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(llm_request)
        last = llm_request.contents[-1]
        tool_result = next((p.function_response for p in last.parts if p.function_response), None)
        if tool_result is None:
            question = " ".join(p.text for p in last.parts if p.text)
            part = types.Part(
                function_call=types.FunctionCall(
                    name="search_osu_knowledge", args={"query": question}
                )
            )
        else:
            part = types.Part(text=ANSWER)
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


@pytest.fixture
def index_client():
    """An in-memory index holding two pages, written through the real writer."""
    client = FakeFirestoreClient()
    writer = FirestoreIndexWriter(SETTINGS, client=client)
    embedder = FakeEmbedder()
    for url, title, text in [
        (
            DINING_URL,
            "Dining Hours",
            "The Beaver Bytes Cafe opens at 7:15 in the morning on weekdays.",
        ),
        (
            "https://oregonstate.edu/parking",
            "Parking",
            "Parking permits are sold by zone each term.",
        ),
    ]:
        writer.replace_page(
            url=url, title=title, chunks=[text], embeddings=embedder.embed_documents([text]),
            content_hash="h", index_fingerprint="fp",
        )  # fmt: skip
    return client


@pytest.fixture
def search_backend(index_client):
    """Wire the search tool to the in-memory index; undo it afterwards."""
    from owe_answering_engine import search

    embedder = FakeEmbedder()
    search.configure(embedder=embedder, reader=FirestoreIndexReader(SETTINGS, client=index_client))
    yield index_client, embedder
    search.configure(embedder=None, reader=None)


@pytest.fixture
def scripted_model(monkeypatch):
    from owe_answering_engine.agent import root_agent

    model = ScriptedLlm(requests=[])
    monkeypatch.setattr(root_agent, "model", model)
    return model
