"""The Model providers and the prices, with no call leaving the machine."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from owe_answering_engine.models import ChatModel, ModelError, TokenUsage, open_model
from owe_answering_engine.models.azure_openai import AzureOpenAIModel
from owe_answering_engine.models.genai import GenAIModel
from owe_answering_engine.pricing import Prices, embedding_cost
from owe_index import ConfigError, load_config
from owe_index.config import AnsweringConfig

REPO = Path(__file__).resolve().parents[2]
DEVELOPMENT = REPO / "deployments" / "development.toml"

COMPLETION = {
    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "2"}}],
    "usage": {
        "prompt_tokens": 1200,
        "completion_tokens": 3,
        "total_tokens": 1203,
        "prompt_tokens_details": {"cached_tokens": 1024},
    },
}


def azure(responses, **options):
    """An Azure OpenAI client whose HTTP answers come from ``responses``, in order."""
    seen: list[httpx.Request] = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        response = responses[len(seen) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    model = AzureOpenAIModel(
        endpoint="https://owe-eval.openai.azure.com/",
        api_key="secret-key",
        deployment=options.get("deployment", "owe-gpt-41-mini"),
        model="gpt-4.1-mini",
        api_version="2024-10-21",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=waits.append,
    )
    return model, seen, waits


# -- Azure OpenAI --------------------------------------------------------------


def test_azure_openai_calls_the_configured_deployment_and_reads_the_usage():
    model, seen, _ = azure([httpx.Response(200, json=COMPLETION)])
    completion = model.complete("the rules", "the material", max_output_tokens=64)

    assert isinstance(model, ChatModel)
    assert (model.provider, model.model, model.deployment) == (
        "azure-openai",
        "gpt-4.1-mini",
        "owe-gpt-41-mini",
    )
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == (
        "https://owe-eval.openai.azure.com/openai/deployments/owe-gpt-41-mini/chat/completions"
        "?api-version=2024-10-21"
    )
    assert request.headers["api-key"] == "secret-key"
    body = json.loads(request.content)
    assert body == {
        "messages": [
            {"role": "system", "content": "the rules"},
            {"role": "user", "content": "the material"},
        ],
        "max_tokens": 64,
        "temperature": 0,
    }
    assert "tools" not in body  # the Model holds no tools
    assert completion.text == "2"
    assert completion.usage == TokenUsage(
        input_tokens=1200, cached_input_tokens=1024, output_tokens=3
    )


def test_a_busy_azure_deployment_is_tried_again_and_the_failed_attempt_has_no_usage():
    busy = httpx.Response(429, headers={"retry-after": "3"}, json={"error": {"message": "busy"}})
    model, seen, waits = azure([busy, httpx.Response(200, json=COMPLETION)])

    completion = model.complete("s", "u", max_output_tokens=8)

    # One completion and one usage: the attempt Azure turned away cost nothing.
    assert completion.usage.input_tokens == 1200
    assert len(seen) == 2 and waits == [3.0]


def test_a_request_azure_rejects_is_not_repeated():
    rejected = httpx.Response(400, json={"error": {"message": "The deployment does not exist."}})
    model, seen, waits = azure([rejected])
    with pytest.raises(ModelError, match="answered 400: The deployment does not exist."):
        model.complete("s", "u", max_output_tokens=8)
    assert len(seen) == 1 and waits == []


def test_an_unreachable_azure_endpoint_fails_after_three_attempts():
    model, seen, waits = azure([httpx.ConnectError("no route")] * 3)
    with pytest.raises(ModelError, match="could not reach Azure OpenAI"):
        model.complete("s", "u", max_output_tokens=8)
    assert len(seen) == 3 and waits == [1.0, 2.0]


def test_a_completion_with_no_usage_is_refused_because_it_cannot_be_charged():
    no_usage = {key: value for key, value in COMPLETION.items() if key != "usage"}
    model, _, _ = azure([httpx.Response(200, json=no_usage)])
    with pytest.raises(ModelError, match="no token usage"):
        model.complete("s", "u", max_output_tokens=8)


def test_a_completion_withheld_by_the_content_filter_is_a_model_error():
    filtered = {**COMPLETION, "choices": [{"finish_reason": "content_filter", "message": {}}]}
    model, _, _ = azure([httpx.Response(200, json=filtered)])
    with pytest.raises(ModelError, match="content filter"):
        model.complete("s", "u", max_output_tokens=8)


def test_usage_without_cached_token_details_counts_no_cached_tokens():
    plain = {**COMPLETION, "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
    model, _, _ = azure([httpx.Response(200, json=plain)])
    assert model.complete("s", "u", max_output_tokens=8).usage == TokenUsage(10, 0, 2)


# -- Google GenAI, kept as a provider ------------------------------------------


class _GenAIClient:
    def __init__(self, usage, text="An answer."):
        self.models, self.calls = self, []
        self._response = SimpleNamespace(text=text, usage_metadata=usage)

    def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        return self._response


def test_google_genai_is_called_with_the_configured_model_and_reads_the_usage():
    usage = SimpleNamespace(
        prompt_token_count=900,
        cached_content_token_count=100,
        candidates_token_count=40,
        thoughts_token_count=25,
    )
    client = _GenAIClient(usage)
    model = GenAIModel(api_key="k", model="a-gemini-model", client=client)

    completion = model.complete("the rules", "the material", max_output_tokens=800)

    assert isinstance(model, ChatModel) and model.provider == "google-genai"
    assert client.calls == [
        {
            "model": "a-gemini-model",
            "contents": "the material",
            "config": {
                "system_instruction": "the rules",
                "max_output_tokens": 800,
                "temperature": 0,
            },
        }
    ]
    assert completion.text == "An answer."
    # Tokens spent thinking are billed as output.
    assert completion.usage == TokenUsage(900, 100, 65)


def test_google_genai_without_usage_is_refused():
    model = GenAIModel(api_key="k", model="m", client=_GenAIClient(None))
    with pytest.raises(ModelError, match="no token usage"):
        model.complete("s", "u", max_output_tokens=8)


# -- the configuration file names the Model ------------------------------------

AZURE_ENV = {
    "AZURE_OPENAI_ENDPOINT": "https://owe-eval.openai.azure.com",
    "AZURE_OPENAI_API_KEY": "k",
}


def test_the_file_names_the_provider_the_model_and_the_deployment():
    answering = AnsweringConfig(model="gpt-4.1-mini", deployment="owe-eval")
    model = open_model(answering, AZURE_ENV)
    assert isinstance(model, AzureOpenAIModel)
    assert (model.model, model.deployment) == ("gpt-4.1-mini", "owe-eval")
    # A deployment named after its model needs no second setting.
    assert open_model(AnsweringConfig(model="gpt-4.1-mini"), AZURE_ENV).deployment == "gpt-4.1-mini"


def test_google_stays_a_provider_the_file_can_name():
    answering = AnsweringConfig(provider="google-genai", model="a-gemini-model")
    model = open_model(answering, {"GOOGLE_API_KEY": "k"})
    assert isinstance(model, GenAIModel) and model.model == "a-gemini-model"


def test_the_code_names_no_model_so_a_file_that_names_none_is_refused():
    with pytest.raises(ConfigError, match=r"\[answering\] model is not set"):
        open_model(AnsweringConfig(), AZURE_ENV)


def test_an_unknown_provider_is_refused_with_the_ones_this_build_has():
    with pytest.raises(ConfigError, match="this build has: azure-openai, google-genai"):
        open_model(AnsweringConfig(provider="someone-else", model="m"), {})


def test_missing_credentials_are_named_by_their_variables():
    with pytest.raises(ConfigError, match="AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY"):
        open_model(AnsweringConfig(model="m"), {})
    custom = AnsweringConfig(model="m", endpoint_env="OWE_ENDPOINT", api_key_env="OWE_KEY")
    with pytest.raises(ConfigError, match="OWE_ENDPOINT, OWE_KEY"):
        open_model(custom, AZURE_ENV)
    with pytest.raises(ConfigError, match="GOOGLE_API_KEY"):
        open_model(AnsweringConfig(provider="google-genai", model="m"), {})


# -- prices --------------------------------------------------------------------


def test_missing_prices_are_refused_and_never_read_as_free():
    with pytest.raises(ConfigError, match="input_usd_per_million or output_usd_per_million"):
        Prices.from_config(AnsweringConfig(model="m"))
    with pytest.raises(ConfigError, match="no output_usd_per_million"):
        Prices.from_config(AnsweringConfig(model="m", input_usd_per_million=0.4))
    with pytest.raises(ConfigError, match="will not\\s+answer"):
        Prices.from_config(AnsweringConfig(model="m", output_usd_per_million=1.6))


def test_cached_input_with_no_price_of_its_own_is_charged_as_input():
    prices = Prices.from_config(
        AnsweringConfig(model="m", input_usd_per_million=0.4, output_usd_per_million=1.6)
    )
    assert prices.cached_input == prices.input == Decimal("0.4")
    assert prices.cost(TokenUsage(1_000_000, 1_000_000, 0)) == Decimal("0.4")


def test_cost_is_exact_at_the_provisional_development_prices():
    prices = Prices.from_config(load_config(DEVELOPMENT).answering)
    assert prices == Prices(Decimal("0.40"), Decimal("0.10"), Decimal("1.60"))
    # 800,000 fresh input, 200,000 cached input, 100,000 output.
    assert prices.cost(TokenUsage(1_000_000, 200_000, 100_000)) == Decimal("0.50")
    assert prices.cost(TokenUsage(0, 0, 0)) == 0
    # One typical question: two calls of about 3,000 input and 150 output tokens.
    assert 2 * prices.cost(TokenUsage(3000, 0, 150)) == Decimal("0.00288")


def test_an_embedding_with_no_price_has_no_cost_rather_than_a_cost_of_zero():
    assert embedding_cost(1000, None) is None
    assert embedding_cost(1_000_000, 0.15) == Decimal("0.15")


def test_the_development_file_is_azure_openai_with_gpt_4_1_mini_and_marked_provisional():
    config = load_config(DEVELOPMENT)
    answering = config.answering
    assert (answering.provider, answering.model) == ("azure-openai", "gpt-4.1-mini")
    assert answering.daily_budget_usd == 250.0
    assert config.store.kind == "postgres"
    text = DEVELOPMENT.read_text(encoding="utf-8")
    assert "PROVISIONAL" in text and "before production" in text
