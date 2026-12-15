from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import FirestoreIndexReader, FirestoreIndexWriter, FirestoreSettings
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder

ENGINE_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ENGINE_ROOT / "agents"
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)

DOCKERFILE = ENGINE_ROOT / "Dockerfile"
CONTAINER_AGENTS_DIR = "/app/agents"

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


def container_command() -> list[str]:
    """The Dockerfile's CMD, as the list of arguments the container runs."""
    lines = [
        line
        for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    ]
    assert len(lines) == 1, "expected exactly one CMD in the answering engine's Dockerfile"
    command = json.loads(lines[0].removeprefix("CMD "))
    assert command[:2] == ["adk", "api_server"] and command[-1] == CONTAINER_AGENTS_DIR
    return command


def build_container_app(agents_dir: Path, monkeypatch):
    """Build the app by running the container's own command through the ADK CLI.

    Only two things differ from the container: the agents folder is
    ``agents_dir`` instead of ``/app/agents``, and the server is captured
    instead of started. Every flag is parsed and applied by ADK itself, so a
    flag ADK does not know, or one that changes how sessions are stored, shows
    up here.
    """
    from google.adk.cli import cli_tools_click

    captured = []
    monkeypatch.setattr(
        cli_tools_click.uvicorn.Server, "run", lambda self: captured.append(self.config.app)
    )
    # ADK switches storage by itself when it detects these hosts; tests must
    # exercise the Dockerfile's flags, not the machine they happen to run on.
    for name in ("K_SERVICE", "KUBERNETES_SERVICE_HOST", "ADK_DISABLE_LOCAL_STORAGE"):
        monkeypatch.delenv(name, raising=False)

    arguments = container_command()[1:-1] + [str(agents_dir)]
    try:
        cli_tools_click.main(arguments, standalone_mode=False)
    except SystemExit as exit_:  # click exits on a bad flag
        raise AssertionError(f"`adk {' '.join(arguments)}` exited with {exit_.code}") from exit_
    assert len(captured) == 1, "the ADK CLI did not start a server"
    return captured[0]
