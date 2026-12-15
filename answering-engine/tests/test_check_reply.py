"""The reply check CI runs against the built container.

It must accept exactly what a healthy server without credentials sends, and
reject everything else, including replies that only look fine in the logs.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from .conftest import AGENTS_DIR, ANSWER, build_container_app

CHECK_PATH = Path(__file__).resolve().parent.parent / "deploy" / "check_reply.py"
spec = importlib.util.spec_from_file_location("owe_check_reply", CHECK_PATH)
check = importlib.util.module_from_spec(spec)
sys.modules["owe_check_reply"] = check
spec.loader.exec_module(check)

RPC_PATH = "/a2a/osu_website_expert"
# The request CI sends, byte for byte in content.
CI_REQUEST = {
    "jsonrpc": "2.0",
    "id": "ci",
    "method": "message/send",
    "params": {
        "message": {
            "kind": "message",
            "messageId": "ci-1",
            "role": "user",
            "parts": [{"kind": "text", "text": "ping"}],
        }
    },
}


def task_reply(state: str, text: str, *, artifacts: list | None = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": "ci",
        "result": {
            "kind": "task",
            "id": "t-1",
            "contextId": "c-1",
            "metadata": {"adk_app_name": "osu_website_expert", "adk_session_id": "c-1"},
            "status": {
                "state": state,
                "message": {"kind": "message", "parts": [{"kind": "text", "text": text}]},
            },
            "artifacts": artifacts or [],
        },
    }


NO_KEY = task_reply("failed", "No API key was provided. Please pass a valid API key.")


def passes(reply, expect="no-credentials", request_id="ci") -> str:
    return check.check_reply(reply, request_id=request_id, expect=expect)


def rejects(reply, match, expect="no-credentials", request_id="ci"):
    with pytest.raises(check.ReplyError, match=match):
        check.check_reply(reply, request_id=request_id, expect=expect)


# -- against the real server, built from the container's command ----------------------


def test_the_real_server_without_credentials_sends_the_reply_ci_expects(monkeypatch):
    """No scripted model here: this is the path the container takes in CI. The
    request stops at the model call because there is no API key, which happens
    before anything is sent over the network."""
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI"):
        monkeypatch.delenv(name, raising=False)

    with TestClient(build_container_app(AGENTS_DIR, monkeypatch)) as http:
        response = http.post(RPC_PATH, json=CI_REQUEST)

    assert response.status_code == 200
    assert "API key" in passes(response.json())
    rejects(response.json(), "expected a completed task", expect="answer")


def test_the_real_server_with_a_working_model_sends_an_answer(
    search_backend, scripted_model, monkeypatch
):
    with TestClient(build_container_app(AGENTS_DIR, monkeypatch)) as http:
        reply = http.post(RPC_PATH, json=CI_REQUEST).json()

    assert ANSWER[:40] in passes(reply, expect="answer")
    rejects(reply, "expected the task to fail for lack of an API key")


def test_the_real_server_s_error_for_an_unknown_method_is_rejected(monkeypatch):
    with TestClient(build_container_app(AGENTS_DIR, monkeypatch)) as http:
        reply = http.post(RPC_PATH, json={**CI_REQUEST, "method": "no/such/method"}).json()
    rejects(reply, "JSON-RPC error")


# -- everything else is rejected --------------------------------------------------------


def test_a_storage_failure_is_rejected_even_though_the_task_failed_as_tasks_do_in_ci():
    rejects(
        task_reply("failed", "[Errno 13] Permission denied: '/app/agents/osu_website_expert/.adk'"),
        "storage or permission error",
    )
    rejects(
        task_reply("failed", "sqlite3.OperationalError: unable to open database file"),
        "storage or permission error",
    )


def test_a_failure_for_any_other_reason_is_rejected():
    rejects(task_reply("failed", "KeyError: 'root_agent'"), "other than missing credentials")
    rejects(task_reply("failed", ""), "other than missing credentials")


def test_a_task_that_did_not_fail_is_rejected_when_no_credentials_exist():
    rejects(task_reply("completed", "answer"), "expected the task to fail")
    rejects(task_reply("working", ""), "expected the task to fail")


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda r: r.update(jsonrpc="1.0"), "not a JSON-RPC 2.0 response"),
        (lambda r: r.pop("jsonrpc"), "not a JSON-RPC 2.0 response"),
        (lambda r: r.update(id="someone-else"), "does not match request id"),
        (lambda r: r.pop("result"), "not an A2A task"),
        (lambda r: r["result"].update(kind="message"), "not an A2A task"),
        (lambda r: r["result"]["metadata"].pop("adk_session_id"), "no session was created"),
        (lambda r: r["result"]["metadata"].update(adk_app_name="other"), "not handled by"),
        (lambda r: r.update(error={"code": -32603, "message": "Internal error"}), "JSON-RPC error"),
    ],
)
def test_malformed_or_mismatched_replies_are_rejected(mutate, match):
    reply = copy.deepcopy(NO_KEY)
    mutate(reply)
    rejects(reply, match)


@pytest.mark.parametrize("reply", [None, [], "ok", 200])
def test_a_reply_that_is_not_an_object_is_rejected(reply):
    rejects(reply, "not a JSON object")


def test_a_completed_task_needs_a_text_answer():
    rejects(task_reply("completed", ""), "without a text answer", expect="answer")
    answered = task_reply(
        "completed", "", artifacts=[{"parts": [{"kind": "text", "text": "Opens at 7:15."}]}]
    )
    assert "Opens at 7:15." in passes(answered, expect="answer")


# -- the command line CI calls -------------------------------------------------------------


def run_cli(tmp_path, content: str | None, *extra) -> int:
    path = tmp_path / "reply.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    return check.main([str(path), "--request-id", "ci", "--expect", "no-credentials", *extra])


def test_command_line_exit_codes(tmp_path, capsys):
    assert run_cli(tmp_path, json.dumps(NO_KEY)) == 0
    assert "OK:" in capsys.readouterr().out

    # What curl leaves behind when the server is unreachable or answers with an
    # HTML error page: an empty or non-JSON file.
    assert run_cli(tmp_path, "") == 1
    assert run_cli(tmp_path, "<html>502 Bad Gateway</html>") == 1
    assert "not JSON" in capsys.readouterr().err

    (tmp_path / "reply.json").unlink()
    assert run_cli(tmp_path, None) == 1
    assert "could not read the reply" in capsys.readouterr().err

    permission = task_reply("failed", "Permission denied: '/app/agents/osu_website_expert/.adk'")
    assert run_cli(tmp_path, json.dumps(permission)) == 1
    assert "storage or permission error" in capsys.readouterr().err


def test_ci_runs_this_check_and_lets_curl_fail_the_step():
    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    step = workflow[workflow.index("The answering engine starts and serves its agent card") :]

    assert "set -euo pipefail" in step
    assert "curl --fail-with-body --silent --show-error --max-time 60" in step
    assert (
        "python3 answering-engine/deploy/check_reply.py reply.json "
        "--request-id ci --expect no-credentials" in step
    )
    # Nothing may swallow a failed request or a failed check.
    post = step[step.index("curl --fail-with-body") : step.index("docker logs engine > engine.log")]
    assert "|| true" not in post
    # The request in the workflow is the one these tests send.
    body = post[post.index("-d '") + 4 : post.index("' \\", post.index("-d '"))]
    assert json.loads(body) == CI_REQUEST
