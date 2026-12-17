"""The Answering Engine's A2A server.

    owe-answering-engine                 serve A2A on port 8080
    owe-answering-engine ask "question"  answer one question on the terminal

It serves two addresses, the same two the Agent Registry and OpenBeavs use:

    /a2a/osu_website_expert                               JSON-RPC (message/send)
    /a2a/osu_website_expert/.well-known/agent-card.json   the agent card

The agent's name is part of its address, and the card's ``name`` and ``url``
must agree with it.

What a caller gets back from ``message/send``:

- An answer: a completed task with one text artifact. The task's metadata
  gives ``owe_outcome`` (``answered``, ``partly_answered``, or ``no_answer``)
  and ``owe_coverage_score`` (2, 1, or 0), so an Agent can act on the outcome
  without reading the prose.
- A refusal for the budget: a JSON-RPC error with code ``BUDGET_ERROR_CODE``
  and ``data.reason = "budget_exhausted"``. No task is created.
- A failure: a task in state ``failed``, with the reason in its status message.

The server starts, and serves its card, without credentials or a database.
The store and the Models are opened on the first question.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCard, InvalidParamsError, JSONRPCError, Part, Task, TextPart
from a2a.utils import new_task
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from a2a.utils.errors import ServerError
from starlette.applications import Starlette

from owe_answering_engine.models import open_model
from owe_answering_engine.pricing import Prices
from owe_answering_engine.workflow import (
    BUDGET_WINDOW,
    Answerer,
    AnsweringFailed,
    BudgetExhausted,
)
from owe_index import ConfigError, IndexSettings, load_config

log = logging.getLogger("owe-answering-engine")

AGENT_NAME = "osu_website_expert"
RPC_PATH = f"/a2a/{AGENT_NAME}"
CARD_PATH = f"{RPC_PATH}{AGENT_CARD_WELL_KNOWN_PATH}"
CARD_FILE = Path(__file__).with_name("agent_card.json")

# JSON-RPC keeps -32000 to -32099 for a server's own errors, and A2A uses the
# first few. This one means: not answered, because the answering budget is spent.
BUDGET_ERROR_CODE = -32050
BUDGET_REASON = "budget_exhausted"

TASKS_KEPT = 200


def open_answerer() -> Answerer:
    """Open the store and the Models the configuration names."""
    settings = IndexSettings.from_env()
    answering = settings.config.answering
    # Each of these refuses a deployment that could answer without counting the cost.
    prices = Prices.from_config(answering)
    usage = settings.usage_log()
    return Answerer(
        embedder=settings.embedder(),
        reader=settings.reader(),
        model=open_model(answering),
        usage=usage,
        prices=prices,
        daily_budget_usd=answering.daily_budget_usd,
        embedding_provider=settings.config.embedding.provider,
        embedding_usd_per_million=settings.config.embedding.usd_per_million,
    )


class _RecentTasks(InMemoryTaskStore):
    """Keeps only the latest tasks. Each question is a task of its own and
    nothing returns to one, so an unbounded store would only grow."""

    async def save(self, task: Task, context: Any = None) -> None:
        await super().save(task, context)
        async with self.lock:
            while len(self.tasks) > TASKS_KEPT:
                del self.tasks[next(iter(self.tasks))]


class OweExecutor(AgentExecutor):
    """Answers each ``message/send`` with one run of the fixed sequence."""

    def __init__(self, open_: Callable[[], Answerer] = open_answerer) -> None:
        self._open = open_
        self._answerer: Answerer | None = None
        self._lock = threading.Lock()

    def _get_answerer(self) -> Answerer:
        with self._lock:
            if self._answerer is None:
                self._answerer = self._open()  # tried again on the next question if it fails
            return self._answerer

    def _answer(self, question: str):
        return self._get_answerer().answer(question)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        question = context.get_user_input().strip()
        if not question or context.message is None:
            raise ServerError(InvalidParamsError(message="The message holds no text to answer."))

        failure = ""
        answer = None
        try:
            # The stores and Model clients block, so the work runs off the event loop.
            answer = await asyncio.to_thread(self._answer, question)
        except BudgetExhausted as stop:
            raise ServerError(
                JSONRPCError(
                    code=BUDGET_ERROR_CODE,
                    message=(
                        f"{stop} The OWE answers again as earlier spending passes out of "
                        "the 24 hours."
                    ),
                    data={
                        "reason": BUDGET_REASON,
                        "budget_usd": float(stop.budget),
                        "spent_usd": float(stop.spent),
                        "window_hours": int(BUDGET_WINDOW.total_seconds() // 3600),
                    },
                )
            ) from stop
        except Exception as exc:  # noqa: BLE001 - reported to the caller as a failed task
            log.exception("A question could not be answered")
            failure = f"The OSU Website Expert could not answer: {exc}"

        task = new_task(context.message)
        task.metadata = {"owe_agent": AGENT_NAME}
        if answer is not None:
            task.metadata |= {
                "owe_outcome": answer.outcome,
                "owe_coverage_score": answer.coverage_score,
            }
        await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        if answer is None:
            await updater.failed(
                updater.new_agent_message([Part(root=TextPart(text=failure[:1000]))])
            )
            return
        await updater.add_artifact([Part(root=TextPart(text=answer.text))], name="answer")
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise ServerError(JSONRPCError(code=-32002, message="A question cannot be cancelled."))


def agent_card(public_url: str = "") -> AgentCard:
    """The card as shipped, with its url moved to this deployment when one is configured."""
    data = json.loads(CARD_FILE.read_text(encoding="utf-8"))
    if public_url:
        data["url"] = public_url.rstrip("/") + RPC_PATH
    return AgentCard(**data)


def build_app(executor: OweExecutor | None = None) -> Starlette:
    """The server. A wrong configuration file stops it here, before it listens."""
    config = load_config()
    handler = DefaultRequestHandler(
        agent_executor=executor or OweExecutor(), task_store=_RecentTasks()
    )
    a2a = A2AStarletteApplication(
        agent_card=agent_card(config.answering.public_url), http_handler=handler
    )
    return Starlette(routes=a2a.routes(rpc_url=RPC_PATH, agent_card_url=CARD_PATH))


def _ask(question: str) -> int:
    """Answer one question on the terminal, with what it cost. For evaluating a Model."""
    try:
        answer = open_answerer().answer(question)
    except BudgetExhausted as stop:
        print(f"REFUSED: {stop}")
        return 2
    except (ConfigError, AnsweringFailed) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(answer.text)
    print(f"\n[outcome: {answer.outcome}; coverage score: {answer.coverage_score}]")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="owe-answering-engine", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    commands = parser.add_subparsers(dest="command")
    ask = commands.add_parser("ask", help="Answer one question on the terminal and exit.")
    ask.add_argument("question")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s")
    if args.command == "ask":
        return _ask(args.question)

    import uvicorn

    uvicorn.run(build_app(), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
