"""A stand-in for the answering Model, so tests call no paid service."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from owe_answering_engine.models import Completion, TokenUsage


@dataclass(frozen=True)
class ModelRequest:
    system: str
    user: str
    max_output_tokens: int


DEFAULT_USAGE = TokenUsage(input_tokens=1000, cached_input_tokens=0, output_tokens=100)


class ScriptedModel:
    """Replies from a script and reports the usage it is told to.

    ``replies`` is a list used in order, or a function of the request. Every
    request is kept in ``requests``.
    """

    provider = "scripted"
    model = "scripted-test-model"

    def __init__(
        self,
        replies: Sequence[str | Exception] | Callable[[ModelRequest], str],
        usage: TokenUsage = DEFAULT_USAGE,
    ) -> None:
        self._replies = replies
        self.usage = usage
        self.requests: list[ModelRequest] = []

    def complete(self, system: str, user: str, *, max_output_tokens: int) -> Completion:
        request = ModelRequest(system, user, max_output_tokens)
        self.requests.append(request)
        if callable(self._replies):
            reply: str | Exception = self._replies(request)
        else:
            reply = self._replies[len(self.requests) - 1]
        if isinstance(reply, Exception):
            raise reply
        return Completion(text=reply, usage=self.usage)
