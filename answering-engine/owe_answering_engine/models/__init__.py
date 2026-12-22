"""The Models the Answering Engine calls, behind one interface.

The deployment's configuration file names the provider, the Model, and its
prices (``[answering]``); the code names no Model. A provider is a module here
and one entry in ``PROVIDERS``.

A Model here is given text and returns text. It holds no tools and takes no
action, so nothing a page says can make the OWE do anything but write.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from owe_index import ConfigError
from owe_index.config import AnsweringConfig


class ModelError(RuntimeError):
    """The Model could not be reached, refused, or returned nothing usable."""


@dataclass(frozen=True)
class TokenUsage:
    """The tokens one call used, as the Model reported them."""

    input_tokens: int  # all input tokens, cached ones included
    cached_input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Completion:
    text: str
    usage: TokenUsage


@runtime_checkable
class ChatModel(Protocol):
    provider: str
    model: str

    def complete(self, system: str, user: str, *, max_output_tokens: int) -> Completion:
        """One call: instructions and material in, text and token usage out."""
        ...


def _azure_openai(answering: AnsweringConfig, env: Mapping[str, str]) -> ChatModel:
    from owe_answering_engine.models.azure_openai import AzureOpenAIModel

    key_name = answering.api_key_env or "AZURE_OPENAI_API_KEY"
    endpoint = (env.get(answering.endpoint_env) or "").strip()
    api_key = (env.get(key_name) or "").strip()
    missing = [
        name
        for name, value in ((answering.endpoint_env, endpoint), (key_name, api_key))
        if not value
    ]
    if missing:
        raise ConfigError("Missing required environment variable(s): " + ", ".join(missing))
    return AzureOpenAIModel(
        endpoint=endpoint,
        api_key=api_key,
        deployment=answering.deployment or answering.model,
        model=answering.model,
        api_version=answering.api_version,
    )


def _google_genai(answering: AnsweringConfig, env: Mapping[str, str]) -> ChatModel:
    from owe_answering_engine.models.genai import GenAIModel

    key_name = answering.api_key_env or "GOOGLE_API_KEY"
    api_key = (env.get(key_name) or "").strip()
    if not api_key:
        raise ConfigError(f"Missing required environment variable(s): {key_name}")
    return GenAIModel(api_key=api_key, model=answering.model)


PROVIDERS: dict[str, Callable[[AnsweringConfig, Mapping[str, str]], ChatModel]] = {
    "azure-openai": _azure_openai,
    "google-genai": _google_genai,
}


def open_model(answering: AnsweringConfig, env: Mapping[str, str] | None = None) -> ChatModel:
    """The Model ``[answering]`` names. The key and endpoint come from the environment."""
    env = os.environ if env is None else env
    if answering.provider not in PROVIDERS:
        raise ConfigError(
            f"[answering] provider is {answering.provider!r}; "
            f"this build has: {', '.join(PROVIDERS)}."
        )
    if not answering.model:
        raise ConfigError(
            "[answering] model is not set. The configuration file must name the Model that answers."
        )
    return PROVIDERS[answering.provider](answering, env)
