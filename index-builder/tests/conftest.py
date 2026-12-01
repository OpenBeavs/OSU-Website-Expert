from __future__ import annotations

import json
from pathlib import Path

import pytest

from owe_index import IndexSettings
from owe_index.firestore_store import FirestoreIndexWriter
from owe_index.testing import FakeEmbedder, FakeFirestoreClient
from owe_index_builder.testing import word_chunker

FIXTURE_SITE = Path(__file__).parent / "fixtures" / "site"
SETTINGS = IndexSettings(project_id="test-project", api_key="unused")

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


@pytest.fixture
def crawl_output(tmp_path):
    """Write a crawler-format file and return its path."""

    def write(urls: dict, name: str = "discovered_urls.json") -> Path:
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "crawl_metadata": {"summary": {"pages_crawled": len(urls), "pages_failed": 0}},
                    "urls": urls,
                }
            ),
            encoding="utf-8",
        )
        return path

    return write
