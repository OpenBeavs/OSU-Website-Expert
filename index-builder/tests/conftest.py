from __future__ import annotations

import json
from pathlib import Path

import pytest

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.stores.firestore import FirestoreIndexWriter, FirestoreSettings
from owe_index.stores.firestore_fake import FakeFirestoreClient
from owe_index.testing import FakeEmbedder
from owe_index_builder.testing import word_chunker

FIXTURE_SITE = Path(__file__).parent / "fixtures" / "site"
SETTINGS = FirestoreSettings(project_id="test-project", dimension=EMBEDDING_DIMENSION)

HOME = "https://oregonstate.edu/"
DINING = "https://dining.oregonstate.edu/hours"
STUB = "https://oregonstate.edu/stub"


@pytest.fixture
def client():
    return FakeFirestoreClient()


@pytest.fixture
def writer(client):
    return FirestoreIndexWriter(SETTINGS, client=client)


@pytest.fixture
def embedder():
    return FakeEmbedder()


@pytest.fixture
def chunker():
    return word_chunker(20)


def crawl_entry(text: str, title: str = "Page", thin: bool = False) -> dict:
    """One entry in the shape the crawler writes to discovered_urls.json."""
    return {
        "depth": 0,
        "domain": "oregonstate.edu",
        "status_code": 200,
        "word_count": len(text.split()),
        "thin": thin,
        "title": title,
        "text": text,
        "crawled_at": "2026-11-30T00:00:00+00:00",
    }


FULL_CRAWL_CONFIG = {"max_pages": 5000, "max_depth": 3}


@pytest.fixture
def crawl_output(tmp_path):
    """Write a crawler-format file and return its path.

    By default it describes a clean crawl at full limits. Pass ``summary`` or
    ``config`` to describe a crawl that lost pages or was a reduced trial.
    """

    def write(
        urls: dict,
        name: str = "discovered_urls.json",
        *,
        summary: dict | None = None,
        config: dict | None = None,
        completed: bool | None = True,
    ) -> Path:
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "crawl_metadata": {
                        **({} if completed is None else {"completed": completed}),
                        "config": FULL_CRAWL_CONFIG if config is None else config,
                        "summary": summary or {"pages_crawled": len(urls), "pages_failed": 0},
                    },
                    "urls": urls,
                }
            ),
            encoding="utf-8",
        )
        return path

    return write


@pytest.fixture(autouse=True)
def crawler_settings_restored(monkeypatch):
    """The command line sets the crawler's page-selection settings on the module.

    Each test starts from, and leaves behind, the crawler's own defaults.
    """
    from owe_index_builder.scrape import crawler

    for name in (
        "CRAWL_MAX_PAGES",
        "CRAWL_MAX_DEPTH",
        "MIN_TEXT_WORDS",
        "CRAWL_FOLLOW_THIN_LINKS",
        "CRAWL_MODE",
    ):
        monkeypatch.setattr(crawler, name, getattr(crawler, name))
    monkeypatch.setattr(crawler, "CRAWL_SCOPE_PREFIXES", [])
