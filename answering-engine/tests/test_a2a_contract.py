"""The public A2A contract OpenBeavs depends on.

The app under test is the one the container serves, ``server.build_app()``.
The Model is scripted, the index is in memory, and so is the usage log, so
nothing here reaches a paid Model or a database.
"""

from __future__ import annotations

import json
import tomllib
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from starlette.testclient import TestClient

from owe_answering_engine import server
from owe_answering_engine.models import ModelError
from owe_answering_engine.server import (
    AGENT_NAME,
    BUDGET_ERROR_CODE,
    OweExecutor,
    build_app,
    build_parser,
)
from owe_index import ConfigError, ModelCall
from owe_index.usage import PURPOSE_ANSWER

from .conftest import (
    ANSWER,
    DINING_URL,
    ENGINE_ROOT,
    FIXTURES,
    PARKING_URL,
    QUESTION,
    container_command,
    covered,
    is_scoring,
)

RPC_PATH = "/a2a/osu_website_expert"
CARD_PATH = "/a2a/osu_website_expert/.well-known/agent-card.json"
CARD = json.loads((FIXTURES / "agent_card.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_deployment(monkeypatch):
    """The tests run as the container does in CI: no configuration, no credentials."""
    for name in ("OWE_CONFIG", "GCP_PROJECT_ID", "GOOGLE_API_KEY", "OWE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)


def serve(parts) -> TestClient:
    return TestClient(build_app(OweExecutor(lambda: parts.answerer)))


@pytest.fixture
def http():
    """The server exactly as the container starts it: nothing opened yet."""
    with TestClient(build_app()) as client:
        yield client


def message_send(text: str, history: list[dict] | None = None) -> dict:
    """The request the OpenBeavs conversation agent sends (A2A 0.3, non-streaming).

    Recorded on 2026-12-21 from OpenBeavsV2's own expert client
    (``conversation_agent.expert_client.send_message``, a2a-sdk 1.3.0 speaking
    0.3) calling this server: the history travels in ``params.metadata`` and the
    call is blocking. The client reads nothing from the reply but the task's
    state and the text parts of its artifacts.
    """
    return {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "configuration": {"blocking": True},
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


# -- discovery (Q1) ------------------------------------------------------------


def test_agent_card_is_identical_to_the_registered_card(http):
    response = http.get(CARD_PATH)
    assert response.status_code == 200
    assert response.json() == CARD


def test_card_names_the_registered_endpoint():
    # The Agent Registry's entry for this expert must use exactly this address.
    # The host is the live Cloud Run service, whose name stays until cutover.
    assert CARD["name"] == "osu_website_expert"
    assert (
        CARD["url"] == "https://osu-rag-agent-716080272371.us-west1.run.app/a2a/osu_website_expert"
    )
    assert CARD["protocolVersion"] == "0.3.0"
    assert CARD["preferredTransport"] == "JSONRPC"


@pytest.mark.parametrize(
    "path",
    [
        "/a2a/osu_website_expert/.well-known/agent.json",
        "/.well-known/agent-card.json",
        "/.well-known/agent.json",
    ],
)
def test_only_the_one_card_address_exists_as_in_production(http, path):
    assert http.get(path).status_code == 404


def test_the_agent_name_the_address_and_the_card_agree():
    # The name is the address.
    assert AGENT_NAME == CARD["name"] == "osu_website_expert"
    assert server.RPC_PATH == RPC_PATH and server.CARD_PATH == CARD_PATH
    assert CARD["url"].endswith(RPC_PATH)
    shipped = json.loads(server.CARD_FILE.read_text(encoding="utf-8"))
    # The served card is the shipped one plus the protocol defaults the library adds.
    assert shipped.items() <= CARD.items()


def test_a_deployment_s_configuration_file_moves_the_card_to_its_own_address(tmp_path, monkeypatch):
    config = tmp_path / "owe.toml"
    config.write_text('[answering]\npublic_url = "https://owe.example.org/"\n', encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(config))
    with TestClient(build_app()) as client:
        card = client.get(CARD_PATH).json()
    assert card["url"] == "https://owe.example.org/a2a/osu_website_expert"
    assert {**card, "url": CARD["url"]} == CARD  # nothing else moves


# -- answering -----------------------------------------------------------------


def test_openbeavs_message_send_returns_a_completed_text_answer(engine):
    parts = engine()
    writes_before = parts.client.writes

    with serve(parts) as http:
        response = http.post(
            RPC_PATH, json=message_send(QUESTION, history=[{"role": "user", "content": "hi"}])
        )

    assert response.status_code == 200
    body = response.json()
    assert "error" not in body, body.get("error")
    result = body["result"]
    assert answer_text(result) == ANSWER
    # An Agent can act on the outcome without reading the prose (Q10).
    assert result["metadata"] == {
        "owe_agent": "osu_website_expert",
        "owe_outcome": "answered",
        "owe_coverage_score": 2,
    }

    # The fixed sequence ran: one search, with the question asked, then one
    # scoring call and one answering call, each given the passages found.
    assert parts.embedder.query_calls == 1
    scoring, answering = parts.model.requests
    assert is_scoring(scoring) and not is_scoring(answering)
    for request in (scoring, answering):
        assert QUESTION in request.user and "opens at 7:15" in request.user
    # Answering wrote nothing to the index, and the question was logged.
    assert parts.client.writes == writes_before
    assert [q.question for q in parts.usage.questions] == [QUESTION]


def test_each_request_is_a_fresh_conversation(engine):
    parts = engine()
    with serve(parts) as http:
        for _ in range(2):
            body = http.post(RPC_PATH, json=message_send("When does the cafe open?")).json()
            assert answer_text(body["result"]).startswith("Beaver Bytes Cafe opens")
    # Two requests, two Model calls each; the second saw none of the first.
    assert len(parts.model.requests) == 4
    assert parts.model.requests[2] == parts.model.requests[0]
    assert parts.model.requests[3] == parts.model.requests[1]


def test_a_question_the_pages_do_not_cover_is_a_completed_task_marked_no_answer(engine):
    parts = engine(covered("0"))
    with serve(parts) as http:
        result = http.post(RPC_PATH, json=message_send("How do I floss a cat?")).json()["result"]
    text = answer_text(result)
    assert text.startswith("I could not find an answer")
    assert "Sources" not in text
    assert result["metadata"]["owe_outcome"] == "no_answer"
    assert result["metadata"]["owe_coverage_score"] == 0


def test_unknown_method_is_a_json_rpc_error_not_a_crash(http):
    body = http.post(
        RPC_PATH, json={"jsonrpc": "2.0", "id": "1", "method": "no/such/method", "params": {}}
    ).json()
    assert body["error"]["code"] == -32601


def test_get_on_the_rpc_address_is_rejected_as_in_production(http):
    assert http.get(RPC_PATH).status_code == 405


# -- the budget refusal (Q13, Q16) ---------------------------------------------


def spend(usage, dollars: str, at) -> None:
    usage.record(
        question="earlier",
        outcome="answered",
        coverage_score=2,
        calls=[ModelCall(PURPOSE_ANSWER, "scripted", "m", 1, 0, 1, Decimal(dollars))],
        asked_at=at,
    )


def test_at_the_budget_every_caller_gets_an_error_that_names_the_budget(engine):
    parts = engine()
    spend(parts.usage, "250", parts.clock.now - timedelta(hours=1))
    request = message_send(QUESTION)

    with serve(parts) as http:
        response = http.post(RPC_PATH, json=request)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == request["id"] and "result" not in body
    error = body["error"]
    assert error["code"] == BUDGET_ERROR_CODE == -32050
    assert "budget" in error["message"].lower() and "$250.00" in error["message"]
    assert error["data"] == {
        "reason": "budget_exhausted",
        "budget_usd": 250.0,
        "spent_usd": 250.0,
        "window_hours": 24,
    }
    # Nothing was spent on the refused question: no search, no Model call.
    assert parts.embedder.query_calls == 0 and parts.model.requests == []
    # The refusal is in the usage log, so the periods the budget stopped answering show there.
    refused = parts.usage.questions[-1]
    assert (refused.question, refused.outcome, refused.calls) == (QUESTION, "refused_budget", [])


def test_answering_resumes_by_itself_as_spending_passes_out_of_the_24_hours(engine):
    parts = engine()
    spend(parts.usage, "250", parts.clock.now - timedelta(hours=23, minutes=59))
    with serve(parts) as http:
        assert http.post(RPC_PATH, json=message_send(QUESTION)).json()["error"]["code"] == -32050
        parts.clock.now += timedelta(minutes=2)
        body = http.post(RPC_PATH, json=message_send(QUESTION)).json()
    assert answer_text(body["result"]) == ANSWER


def test_a_refusal_and_a_failure_can_be_told_apart_by_machine(engine):
    # A failure is a task in state "failed"; a refusal is a JSON-RPC error with its own code.
    parts = engine([ModelError("the Model is unreachable")])
    with serve(parts) as http:
        body = http.post(RPC_PATH, json=message_send(QUESTION)).json()

    assert "error" not in body
    result = body["result"]
    assert result["kind"] == "task" and result["status"]["state"] == "failed"
    reason = result["status"]["message"]["parts"][0]["text"]
    assert "could not answer" in reason and "the Model is unreachable" in reason
    assert result["metadata"] == {"owe_agent": "osu_website_expert"}
    assert not result.get("artifacts")
    assert parts.usage.questions[-1].outcome == "failed"


# -- a deployment that is not configured ---------------------------------------


def test_the_server_starts_and_serves_its_card_with_no_configuration(http):
    assert http.get(CARD_PATH).status_code == 200


def test_a_question_to_an_unconfigured_server_fails_and_says_what_is_missing(http):
    result = http.post(RPC_PATH, json=message_send(QUESTION)).json()["result"]
    assert result["status"]["state"] == "failed"
    reason = result["status"]["message"]["parts"][0]["text"]
    assert "Missing required environment variable(s): GCP_PROJECT_ID, GOOGLE_API_KEY" in reason


def test_the_store_and_models_are_opened_again_on_the_next_question_after_a_failure(engine):
    parts = engine()
    attempts = []

    def open_():
        attempts.append(1)
        if len(attempts) == 1:
            raise ConfigError("Missing required environment variable(s): OWE_DATABASE_URL")
        return parts.answerer

    with TestClient(build_app(OweExecutor(open_))) as http:
        first = http.post(RPC_PATH, json=message_send(QUESTION)).json()["result"]
        second = http.post(RPC_PATH, json=message_send(QUESTION)).json()["result"]
        http.post(RPC_PATH, json=message_send(QUESTION))
    assert first["status"]["state"] == "failed"
    assert answer_text(second) == ANSWER
    assert len(attempts) == 2  # opened once it worked, and kept


def test_a_wrong_configuration_file_stops_the_server_before_it_listens(tmp_path, monkeypatch):
    config = tmp_path / "owe.toml"
    config.write_text("[answering]\nmodle = 'x'\n", encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(config))
    with pytest.raises(ConfigError, match="no setting named modle"):
        build_app()


def test_a_message_with_no_text_is_refused_as_invalid(engine):
    parts = engine()
    request = message_send("x")
    request["params"]["message"]["parts"] = [{"kind": "text", "text": "   "}]
    with serve(parts) as http:
        body = http.post(RPC_PATH, json=request).json()
    assert body["error"]["code"] == -32602
    assert parts.model.requests == []


# -- the container -------------------------------------------------------------


def test_the_container_runs_the_server_on_all_interfaces_at_port_8080():
    command = container_command()
    assert command == ["owe-answering-engine", "--host=0.0.0.0", "--port=8080"]
    # The command is the package's own entry point, and its flags are ones it takes.
    project = tomllib.loads((ENGINE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["scripts"][command[0]] == "owe_answering_engine.server:main"
    args = build_parser().parse_args(command[1:])
    assert (args.host, args.port, args.command) == ("0.0.0.0", 8080, None)


def test_the_server_keeps_no_more_than_the_latest_tasks(engine, monkeypatch):
    # Each question is a task of its own; an always-on server must not keep them all.
    monkeypatch.setattr(server, "TASKS_KEPT", 3)
    parts = engine()
    executor = OweExecutor(lambda: parts.answerer)
    app = build_app(executor)
    with TestClient(app) as http:
        for _ in range(6):
            body = http.post(RPC_PATH, json=message_send(QUESTION)).json()
            assert answer_text(body["result"]) == ANSWER
    store = app.routes[0].endpoint.__self__.handler.request_handler.task_store
    assert len(store.tasks) == 3


def test_sources_are_the_pages_the_search_returned(engine):
    parts = engine()
    with serve(parts) as http:
        text = answer_text(http.post(RPC_PATH, json=message_send(QUESTION)).json()["result"])
    assert text.endswith(f"Sources:\n- {DINING_URL}\n- {PARKING_URL}")


def test_asking_on_the_terminal_without_configuration_says_what_is_missing(capsys):
    assert server.main(["ask", "ping"]) == 1
    assert "FAILED: Missing required environment variable(s)" in capsys.readouterr().err
