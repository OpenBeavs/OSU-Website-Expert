"""The public A2A contract OpenBeavs depends on.

The app under test is built by running the Dockerfile's own command through
the ADK command line, against the same ``agents/`` folder the container
serves. The model is scripted and the index is in memory, so nothing here
reaches Gemini or Firestore.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import uuid

import pytest
from starlette.testclient import TestClient

from .conftest import (
    AGENTS_DIR,
    ANSWER,
    DINING_URL,
    FIXTURES,
    build_container_app,
    container_command,
)

RPC_PATH = "/a2a/osu_rag_agent"
CARD_PATH = "/a2a/osu_rag_agent/.well-known/agent-card.json"
LIVE_CARD = json.loads((FIXTURES / "live_agent_card.json").read_text(encoding="utf-8"))


@pytest.fixture
def app(monkeypatch):
    """The app exactly as the container builds it (see ``build_container_app``)."""
    return build_container_app(AGENTS_DIR, monkeypatch)


@pytest.fixture
def http(app):
    with TestClient(app) as client:
        yield client


def message_send(text: str, history: list[dict] | None = None) -> dict:
    """The request the OpenBeavs conversation agent sends (A2A 0.3, non-streaming)."""
    return {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "message": {
                "kind": "message",
                "messageId": str(uuid.uuid4()),
                "role": "user",
                "parts": [{"kind": "text", "text": text}],
            },
            "metadata": {"history": history or []},
        },
    }


def answer_text(result: dict) -> str:
    """Read the answer the way OpenBeavs does: a message, or a completed task's artifacts."""
    if result["kind"] == "message":
        parts = result["parts"]
    else:
        assert result["status"]["state"] == "completed", result["status"]
        parts = [p for artifact in result["artifacts"] for p in artifact["parts"]]
    return "\n".join(p["text"] for p in parts if p.get("kind") == "text" and p["text"].strip())


# -- discovery -----------------------------------------------------------------


def test_agent_card_is_identical_to_the_one_production_serves(http):
    response = http.get(CARD_PATH)
    assert response.status_code == 200
    assert response.json() == LIVE_CARD


def test_card_names_the_registered_endpoint():
    # The Agent Registry's seeded entry for this expert uses exactly this address.
    assert LIVE_CARD["name"] == "osu_rag_agent"
    assert (
        LIVE_CARD["url"] == "https://osu-rag-agent-716080272371.us-west1.run.app/a2a/osu_rag_agent"
    )
    assert LIVE_CARD["protocolVersion"] == "0.3.0"
    assert LIVE_CARD["preferredTransport"] == "JSONRPC"


@pytest.mark.parametrize(
    "path",
    [
        "/a2a/osu_rag_agent/.well-known/agent.json",
        "/.well-known/agent-card.json",
        "/.well-known/agent.json",
    ],
)
def test_only_the_one_card_address_exists_as_in_production(http, path):
    assert http.get(path).status_code == 404


def test_the_agent_folder_name_matches_the_agent_and_the_card():
    from owe_answering_engine.agent import AGENT_NAME, root_agent

    folder = AGENTS_DIR / "osu_rag_agent"
    assert (folder / "agent.json").is_file() and (folder / "agent.py").is_file()
    assert json.loads((folder / "agent.json").read_text(encoding="utf-8"))["name"] == AGENT_NAME
    assert root_agent.name == AGENT_NAME == "osu_rag_agent"
    assert [p.name for p in AGENTS_DIR.iterdir() if (p / "agent.json").is_file()] == [AGENT_NAME]


# -- answering -----------------------------------------------------------------


def test_openbeavs_message_send_returns_a_completed_text_answer(
    http, search_backend, scripted_model
):
    client, embedder = search_backend
    writes_before = client.writes
    question = "When does the Beaver Bytes Cafe open?"

    response = http.post(
        RPC_PATH,
        json=message_send(question, history=[{"role": "user", "content": "hi"}]),
    )

    assert response.status_code == 200
    body = response.json()
    assert "error" not in body, body.get("error")
    assert answer_text(body["result"]) == ANSWER

    # The agent searched the index before answering, with the question it was asked...
    assert embedder.query_calls == 1
    tool_call, final = scripted_model.requests
    tool_result = next(p.function_response for p in final.contents[-1].parts if p.function_response)
    assert tool_result.name == "search_osu_knowledge"
    assert tool_result.response["status"] == "success"
    assert tool_result.response["results"][0]["url"] == DINING_URL
    assert question in " ".join(p.text or "" for p in tool_call.contents[-1].parts)
    # ...and answering wrote nothing to the index.
    assert client.writes == writes_before


def test_each_request_is_a_fresh_conversation(http, search_backend, scripted_model):
    for _ in range(2):
        body = http.post(RPC_PATH, json=message_send("When does the cafe open?")).json()
        assert answer_text(body["result"]) == ANSWER
    # Two requests, two model turns each; the second saw none of the first.
    assert len(scripted_model.requests) == 4
    assert len(scripted_model.requests[2].contents) == len(scripted_model.requests[0].contents)


def test_unknown_method_is_a_json_rpc_error_not_a_crash(http):
    body = http.post(
        RPC_PATH, json={"jsonrpc": "2.0", "id": "1", "method": "no/such/method", "params": {}}
    ).json()
    assert body["error"]["code"] == -32601


def test_get_on_the_rpc_address_is_rejected_as_in_production(http):
    assert http.get(RPC_PATH).status_code == 405


# -- the container's storage (the image runs as a user who cannot write /app/agents) --


def test_the_container_command_keeps_sessions_in_memory():
    command = container_command()
    assert "--no_use_local_storage" in command
    assert "--a2a" in command and "--port=8080" in command and "--host=0.0.0.0" in command
    # Nothing that would point sessions or artifacts at a file or database.
    assert not any(
        a.startswith(("--session_service_uri", "--artifact_service_uri")) for a in command
    )


def test_answering_leaves_nothing_behind_in_the_agents_folder(
    http, search_backend, scripted_model, tmp_path, monkeypatch
):
    """With the container's command, a question must not create a session
    database (ADK's default is ``<agents>/<agent>/.adk/``)."""
    agents = tmp_path / "agents"
    shutil.copytree(AGENTS_DIR, agents, ignore=shutil.ignore_patterns("__pycache__", ".adk"))
    with TestClient(build_container_app(agents, monkeypatch)) as client:
        body = client.post(RPC_PATH, json=message_send("When does the cafe open?")).json()

    assert answer_text(body["result"]) == ANSWER
    created = sorted(
        p.relative_to(agents).as_posix() for p in agents.rglob("*") if "__pycache__" not in p.parts
    )
    assert created == [
        "osu_rag_agent",
        "osu_rag_agent/__init__.py",
        "osu_rag_agent/agent.json",
        "osu_rag_agent/agent.py",
    ]


def test_default_adk_storage_would_write_into_the_agents_folder(
    search_backend, scripted_model, tmp_path, monkeypatch
):
    """Why the flag is needed: without it, the same question writes a session
    database under the agents folder, which the container's user cannot do."""
    from google.adk.cli.fast_api import get_fast_api_app

    for name in ("K_SERVICE", "KUBERNETES_SERVICE_HOST", "ADK_DISABLE_LOCAL_STORAGE"):
        monkeypatch.delenv(name, raising=False)
    agents = tmp_path / "agents"
    shutil.copytree(AGENTS_DIR, agents, ignore=shutil.ignore_patterns("__pycache__", ".adk"))

    app = get_fast_api_app(agents_dir=str(agents), web=False, a2a=True)  # ADK's defaults
    with TestClient(app) as client:
        client.post(RPC_PATH, json=message_send("When does the cafe open?"))

    assert any(p.name == ".adk" for p in agents.rglob("*"))


READ_ONLY = stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user, as in the container",
)
@pytest.mark.parametrize(
    "agents_mode, agent_mode",
    [
        # The image as built: nothing under /app/agents is writable by appuser.
        (READ_ONLY, READ_ONLY),
        # The layout that fails without --no_use_local_storage: ADK sees a
        # writable agents folder, chooses file storage, and then cannot create
        # <agent>/.adk when the first question arrives. The card is still
        # served, so only a question exposes it.
        (stat.S_IRWXU, READ_ONLY),
    ],
    ids=["nothing-writable", "only-top-folder-writable"],
)
def test_questions_are_answered_when_the_agent_folder_cannot_be_written(
    search_backend, scripted_model, tmp_path, monkeypatch, agents_mode, agent_mode
):
    agents = tmp_path / "agents"
    shutil.copytree(AGENTS_DIR, agents, ignore=shutil.ignore_patterns("__pycache__", ".adk"))
    (agents / "osu_rag_agent").chmod(agent_mode)
    agents.chmod(agents_mode)
    try:
        assert not os.access(agents / "osu_rag_agent", os.W_OK)
        with TestClient(build_container_app(agents, monkeypatch)) as client:
            assert client.get(CARD_PATH).json() == LIVE_CARD
            body = client.post(RPC_PATH, json=message_send("When does the cafe open?")).json()
        assert "error" not in body, body.get("error")
        assert answer_text(body["result"]) == ANSWER
    finally:
        agents.chmod(stat.S_IRWXU)
        (agents / "osu_rag_agent").chmod(stat.S_IRWXU)
