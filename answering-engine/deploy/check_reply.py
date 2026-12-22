#!/usr/bin/env python3
"""Check the answering engine's reply to one A2A question.

    python answering-engine/deploy/check_reply.py reply.json --request-id ci --expect not-configured

Used by CI against the freshly built container, which has no configuration,
and usable by hand against a deployed candidate (``--expect answer``).

It passes only when the reply shows the request went all the way through the
server: a well-formed JSON-RPC 2.0 response to *this* request, carrying a task
the OSU Website Expert created. Then:

``--expect not-configured``  the task must have failed, and for exactly one
    reason: the deployment's configuration or credentials are missing. Any
    other failure (a storage or permission error, a crash, an unknown method)
    fails the check.
``--expect answer``  the task must have completed with a non-empty text answer.

A refusal for the answering budget is a JSON-RPC error, not a task, and fails
either check with the budget named in the message.

Standard library only. Exit code 0 on success, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

AGENT_NAME = "osu_website_expert"
NOT_CONFIGURED_MARKERS = ("environment variable", "configuration file", "[store]", "[answering]")
STORAGE_MARKERS = (
    "permission denied",
    "permissionerror",
    "unable to open database",
    "readonly database",
    "read-only file system",
)


class ReplyError(Exception):
    """The reply is not what a healthy server sends."""


def _texts(parts: Any) -> list[str]:
    return [
        p["text"]
        for p in parts or []
        if isinstance(p, dict) and p.get("kind") == "text" and str(p.get("text", "")).strip()
    ]


def check_reply(reply: Any, *, request_id: str, expect: str) -> str:
    """Return a one-line description of a good reply, or raise ``ReplyError``."""
    if not isinstance(reply, dict):
        raise ReplyError("the reply is not a JSON object")
    if reply.get("jsonrpc") != "2.0":
        raise ReplyError(f"not a JSON-RPC 2.0 response (jsonrpc={reply.get('jsonrpc')!r})")
    if reply.get("id") != request_id:
        raise ReplyError(
            f"response id {reply.get('id')!r} does not match request id {request_id!r}"
        )
    if "error" in reply:
        raise ReplyError(f"JSON-RPC error: {json.dumps(reply['error'])[:300]}")

    result = reply.get("result")
    if not isinstance(result, dict) or result.get("kind") != "task":
        raise ReplyError("the result is not an A2A task")

    metadata = result.get("metadata") or {}
    if metadata.get("owe_agent") != AGENT_NAME:
        raise ReplyError(f"the task was not handled by {AGENT_NAME} (metadata: {metadata})")

    status = result.get("status") or {}
    state = status.get("state")
    status_text = " ".join(_texts((status.get("message") or {}).get("parts")))
    lowered = status_text.lower()

    if any(marker in lowered for marker in STORAGE_MARKERS):
        raise ReplyError(f"the server hit a storage or permission error: {status_text[:300]}")

    if expect == "not-configured":
        if state != "failed":
            raise ReplyError(
                f"expected the task to fail for lack of configuration; state is {state!r}"
            )
        if not any(marker in lowered for marker in NOT_CONFIGURED_MARKERS):
            raise ReplyError(
                "the task failed for a reason other than missing configuration: "
                f"{status_text[:300] or '(no reason given)'}"
            )
        return f"request reached the workflow and stopped there as expected: {status_text[:120]}"

    if state != "completed":
        raise ReplyError(f"expected a completed task; state is {state!r}: {status_text[:300]}")
    answer = " ".join(
        text for artifact in result.get("artifacts") or [] for text in _texts(artifact.get("parts"))
    )
    if not answer:
        raise ReplyError("the task completed without a text answer")
    return f"answered: {answer[:160]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("reply", help="File holding the HTTP response body.")
    parser.add_argument("--request-id", required=True, help="The JSON-RPC id that was sent.")
    parser.add_argument("--expect", choices=("not-configured", "answer"), required=True)
    args = parser.parse_args(argv)

    try:
        raw = Path(args.reply).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"FAIL: could not read the reply: {exc}", file=sys.stderr)
        return 1
    try:
        reply = json.loads(raw)
    except ValueError:
        print(f"FAIL: the reply is not JSON: {raw[:300]!r}", file=sys.stderr)
        return 1

    try:
        print("OK: " + check_reply(reply, request_id=args.request_id, expect=args.expect))
    except ReplyError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
