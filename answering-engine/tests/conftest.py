from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from owe_answering_engine.pricing import Prices
from owe_answering_engine.testing import ModelRequest, ScriptedModel
from owe_answering_engine.workflow import SCORE_INSTRUCTIONS, Answerer
from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import FirestoreIndexReader, FirestoreIndexWriter, FirestoreSettings
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder, MemoryUsageLog

ENGINE_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)
DOCKERFILE = ENGINE_ROOT / "Dockerfile"

DINING_URL = "https://dining.oregonstate.edu/hours"
PARKING_URL = "https://oregonstate.edu/parking"
QUESTION = "When does the Beaver Bytes Cafe open?"
MODEL_ANSWER = "Beaver Bytes Cafe opens at 7:15 am on weekdays."
# The search returns both pages of the index, nearest first, and both are sources.
ANSWER = f"{MODEL_ANSWER}\n\nSources:\n- {DINING_URL}\n- {PARKING_URL}"

# The provisional development prices, US dollars per million tokens.
PRICES = Prices(input=Decimal("0.40"), cached_input=Decimal("0.10"), output=Decimal("1.60"))
# ScriptedModel's default usage is 1,000 input and 100 output tokens a call.
CALL_COST = Decimal("0.00056")
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def is_scoring(request: ModelRequest) -> bool:
    return request.system == SCORE_INSTRUCTIONS


def covered(score: str = "2", answer: str = MODEL_ANSWER):
    """A Model that gives ``score`` when asked to score, and ``answer`` when asked to answer."""
    return lambda request: score if is_scoring(request) else answer


@pytest.fixture
def index_client():
    """An in-memory index holding two pages, written through the real writer."""
    client = FakeFirestoreClient()
    writer = FirestoreIndexWriter(SETTINGS, client=client)
    embedder = FakeEmbedder()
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
    return client


@pytest.fixture
def engine(index_client):
    """Build an Answerer over the in-memory index, a scripted Model, and an in-memory usage log.

    ``engine(replies)`` returns the parts, so a test can read what was asked
    of the Model and what was logged. ``engine.clock`` can be moved.
    """
    clock = SimpleNamespace(now=NOW)

    def build(replies=None, **options) -> SimpleNamespace:
        parts = SimpleNamespace(
            model=options.pop("model", None) or ScriptedModel(replies or covered()),
            usage=options.pop("usage", None) or MemoryUsageLog(),
            embedder=FakeEmbedder(),
            client=options.pop("client", index_client),
            clock=clock,
        )
        parts.answerer = Answerer(
            embedder=parts.embedder,
            reader=FirestoreIndexReader(SETTINGS, client=parts.client),
            model=parts.model,
            usage=parts.usage,
            prices=options.pop("prices", PRICES),
            daily_budget_usd=options.pop("daily_budget_usd", 250.0),
            embedding_provider="fake",
            clock=lambda: clock.now,
            **options,
        )
        return parts

    build.clock = clock
    return build


def container_command() -> list[str]:
    """The Dockerfile's CMD, as the list of arguments the container runs."""
    lines = [
        line
        for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    ]
    assert len(lines) == 1, "expected exactly one CMD in the answering engine's Dockerfile"
    return json.loads(lines[0].removeprefix("CMD "))
