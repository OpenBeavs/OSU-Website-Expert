"""Azure OpenAI chat completions, called over HTTPS with no SDK between.

The request goes to one deployment of one Azure OpenAI resource:

    POST {endpoint}/openai/deployments/{deployment}/chat/completions?api-version=...

The deployment's name, the Model it serves, the endpoint, and the API version
all come from the configuration file and the environment.

A request that fails in transit, or that Azure turns away as busy, is tried
again. Those attempts produce no completion and no usage. A response that
carries a completion always carries its usage, and one that does not is
refused, because a call whose tokens are unknown cannot be charged to the
budget.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from owe_answering_engine.models import Completion, ModelError, TokenUsage

PROVIDER = "azure-openai"
ATTEMPTS = 3
RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
TIMEOUT_SECONDS = 60.0
MAX_WAIT_SECONDS = 20.0


class AzureOpenAIModel:
    provider = PROVIDER

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        deployment: str,
        model: str,
        api_version: str,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self.deployment = deployment
        self._url = f"{endpoint.rstrip('/')}/openai/deployments/{deployment}/chat/completions"
        self._api_key = api_key
        self._api_version = api_version
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    def complete(self, system: str, user: str, *, max_output_tokens: int) -> Completion:
        body = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_output_tokens,
            "temperature": 0,
        }
        problem = ""
        for attempt in range(1, ATTEMPTS + 1):
            wait = float(2 ** (attempt - 1))
            try:
                response = self._client.post(
                    self._url,
                    params={"api-version": self._api_version},
                    headers={"api-key": self._api_key},
                    json=body,
                )
            except httpx.TransportError as exc:
                problem = f"could not reach Azure OpenAI: {exc}"
            else:
                if response.status_code == 200:
                    return self._read(response)
                problem = f"Azure OpenAI answered {response.status_code}: {_reason(response)}"
                if response.status_code not in RETRY_STATUSES:
                    break
                wait = _retry_after(response) or wait
            if attempt < ATTEMPTS:
                self._sleep(min(wait, MAX_WAIT_SECONDS))
        raise ModelError(f"The call to deployment {self.deployment} failed: {problem}")

    def _read(self, response: httpx.Response) -> Completion:
        try:
            data = response.json()
            choice = data["choices"][0]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError("Azure OpenAI returned a response with no completion.") from exc
        if choice.get("finish_reason") == "content_filter":
            raise ModelError("Azure OpenAI's content filter withheld the completion.")

        usage = data.get("usage")
        if not isinstance(usage, dict) or "prompt_tokens" not in usage:
            raise ModelError(
                "Azure OpenAI returned a completion with no token usage, so its cost "
                "cannot be counted."
            )
        details = usage.get("prompt_tokens_details") or {}
        return Completion(
            text=(choice.get("message") or {}).get("content") or "",
            usage=TokenUsage(
                input_tokens=int(usage["prompt_tokens"]),
                cached_input_tokens=int(details.get("cached_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
            ),
        )


def _reason(response: httpx.Response) -> str:
    try:
        error: Any = response.json().get("error") or {}
        return str(error.get("message") or error.get("code") or "")[:300]
    except (ValueError, AttributeError):
        return response.text[:300]


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None
