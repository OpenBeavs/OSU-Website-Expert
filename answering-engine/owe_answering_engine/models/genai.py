"""Google GenAI, kept as a provider the configuration file can name."""

from __future__ import annotations

from threading import Lock
from typing import Any

from owe_answering_engine.models import Completion, ModelError, TokenUsage

PROVIDER = "google-genai"


class GenAIModel:
    provider = PROVIDER

    def __init__(self, *, api_key: str, model: str, client: Any | None = None) -> None:
        self.model = model
        self._api_key = api_key
        self._client = client
        self._client_lock = Lock()

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is None:
                from google import genai  # imported on first use to keep start-up fast

                self._client = genai.Client(api_key=self._api_key)
            return self._client

    def complete(self, system: str, user: str, *, max_output_tokens: int) -> Completion:
        try:
            response = self._get_client().models.generate_content(
                model=self.model,
                contents=user,
                config={
                    "system_instruction": system,
                    "max_output_tokens": max_output_tokens,
                    "temperature": 0,
                },
            )
        except Exception as exc:  # noqa: BLE001 - the SDK raises many kinds
            raise ModelError(f"The call to {self.model} failed: {exc}") from exc

        usage = getattr(response, "usage_metadata", None)
        if usage is None or getattr(usage, "prompt_token_count", None) is None:
            raise ModelError(
                f"{self.model} returned a completion with no token usage, so its cost "
                "cannot be counted."
            )
        # Tokens the Model spent thinking are billed as output.
        output = (usage.candidates_token_count or 0) + (
            getattr(usage, "thoughts_token_count", None) or 0
        )
        try:
            text = response.text or ""
        except ValueError:  # the response holds no text part
            text = ""
        return Completion(
            text=text,
            usage=TokenUsage(
                input_tokens=int(usage.prompt_token_count),
                cached_input_tokens=int(getattr(usage, "cached_content_token_count", None) or 0),
                output_tokens=int(output),
            ),
        )
