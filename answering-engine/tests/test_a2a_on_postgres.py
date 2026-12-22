"""The A2A server answering from the PostgreSQL store, as a deployment runs it.

The other A2A tests use the in-memory index and usage log. Here the index, the
usage log and the budget are PostgreSQL's, in a schema of this test's own, and
the Model is scripted. Skipped without ``OWE_TEST_DATABASE_URL``; CI names one
and fails if this is skipped.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from starlette.testclient import TestClient

from owe_answering_engine.server import BUDGET_ERROR_CODE, OweExecutor, build_app
from owe_answering_engine.testing import ScriptedModel
from owe_answering_engine.workflow import Answerer
from owe_index.testing import FakeEmbedder

from .conftest import ANSWER, CALL_COST, DINING_URL, PARKING_URL, PRICES, QUESTION, covered
from .test_a2a_contract import RPC_PATH, answer_text, message_send

HISTORY = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"}]


@pytest.fixture(autouse=True)
def no_deployment(monkeypatch):
    for name in ("OWE_CONFIG", "GCP_PROJECT_ID", "GOOGLE_API_KEY", "OWE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def serve(postgres):
    """``serve(budget)`` is the server over an index of two pages in PostgreSQL."""
    embedder = FakeEmbedder()
    writer = postgres.writer()
    for url, title, text in [
        (
            DINING_URL,
            "Dining Hours",
            "The Beaver Bytes Cafe opens at 7:15 in the morning on weekdays.",
        ),
        (PARKING_URL, "Parking", "Parking permits are sold by zone each term."),
    ]:
        writer.replace_page(
            url=url, title=title, chunks=[text], embeddings=embedder.embed_documents([text]),
            content_hash="h", index_fingerprint="fp",
        )  # fmt: skip

    def build(daily_budget_usd: float = 250.0) -> TestClient:
        answerer = Answerer(
            embedder=embedder,
            reader=postgres.reader(),
            model=ScriptedModel(covered()),
            usage=postgres.usage_log(),
            prices=PRICES,
            daily_budget_usd=daily_budget_usd,
            embedding_provider="fake",
        )
        return TestClient(build_app(OweExecutor(lambda: answerer)))

    return build


def test_an_openbeavs_question_is_answered_and_logged_in_postgresql(serve, postgres):
    with serve() as http:
        body = http.post(RPC_PATH, json=message_send(QUESTION, HISTORY)).json()

    assert "error" not in body, body.get("error")
    assert answer_text(body["result"]) == ANSWER
    assert body["result"]["metadata"]["owe_outcome"] == "answered"
    assert postgres.query(
        "SELECT question, outcome, coverage_score FROM {schema}.question_log"
    ) == [(QUESTION, "answered", 2)]
    calls = postgres.query(
        "SELECT purpose, cost_usd FROM {schema}.model_calls ORDER BY purpose"
    )  # fmt: skip
    assert [purpose for purpose, _ in calls] == ["answer", "coverage_score", "question_embedding"]
    assert [cost for purpose, cost in calls if purpose != "question_embedding"] == [CALL_COST] * 2


def test_the_budget_is_enforced_from_the_log_in_postgresql(serve, postgres):
    # One answered question costs two Model calls; a budget of one call's cost is then spent.
    with serve(daily_budget_usd=float(CALL_COST)) as http:
        first = http.post(RPC_PATH, json=message_send(QUESTION, HISTORY)).json()
        second = http.post(RPC_PATH, json=message_send(QUESTION, HISTORY)).json()

    assert answer_text(first["result"]) == ANSWER
    assert second["error"]["code"] == BUDGET_ERROR_CODE
    assert second["error"]["data"]["reason"] == "budget_exhausted"
    assert Decimal(str(second["error"]["data"]["spent_usd"])) == CALL_COST * 2
    outcomes = postgres.query("SELECT outcome FROM {schema}.question_log ORDER BY id")
    assert [outcome for (outcome,) in outcomes] == ["answered", "refused_budget"]
