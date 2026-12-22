"""Fixtures every package's tests share: a PostgreSQL database for one test.

The PostgreSQL tests need a server with the pgvector extension. Name it in
``OWE_TEST_DATABASE_URL``; without it they are skipped. CI starts one and sets
``OWE_REQUIRE_POSTGRES_TESTS``, which turns the skip into a failure, so the
PostgreSQL store can never go untested there. Each test gets a schema of its
own, dropped afterwards, so the tests never touch another schema's tables.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import replace

import pytest

from owe_index.embedders.genai import EMBEDDING_DIMENSION
from owe_index.testing import FakeEmbedder

TEST_DATABASE_ENV = "OWE_TEST_DATABASE_URL"
REQUIRE_ENV = "OWE_REQUIRE_POSTGRES_TESTS"


class PostgresTestDatabase:
    """One test's schema, and the stores opened on it."""

    def __init__(self, url: str) -> None:
        from owe_index.stores.postgres import PostgresSettings

        self.settings = PostgresSettings(
            url=url,
            dimension=EMBEDDING_DIMENSION,
            embedding_model=FakeEmbedder.model,
            schema=f"owe_test_{uuid.uuid4().hex[:12]}",
        )
        self._opened: list = []

    def _track(self, store):
        self._opened.append(store)
        return store

    def with_embedder(self, model: str, dimension: int):
        """The same schema, as a deployment configured for another embedder sees it."""
        return replace(self.settings, embedding_model=model, dimension=dimension)

    def writer(self, settings=None, **options):
        from owe_index.stores.postgres import PostgresIndexWriter

        return self._track(PostgresIndexWriter(settings or self.settings, **options))

    def reader(self, settings=None):
        from owe_index.stores.postgres import PostgresIndexReader

        return self._track(PostgresIndexReader(settings or self.settings))

    def usage_log(self):
        from owe_index.stores.postgres import PostgresUsageLog

        return self._track(PostgresUsageLog(self.settings))

    def query(self, statement: str, parameters: tuple = ()) -> list[tuple]:
        """Run one statement on a connection of the test's own. ``{schema}`` is filled in."""
        import psycopg

        with psycopg.connect(self.settings.url, autocommit=True) as conn:
            cursor = conn.execute(statement.format(schema=self.settings.schema), parameters)
            return cursor.fetchall() if cursor.description else []

    def tables(self) -> set[str]:
        rows = self.query(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
            (self.settings.schema,),
        )
        return {name for (name,) in rows}

    def drop(self) -> None:
        for store in self._opened:
            store.close()
        self.query("DROP SCHEMA IF EXISTS {schema} CASCADE")


@pytest.fixture
def postgres():
    url = os.environ.get(TEST_DATABASE_ENV, "").strip()
    if not url:
        if os.environ.get(REQUIRE_ENV):
            pytest.fail(f"{REQUIRE_ENV} is set, but {TEST_DATABASE_ENV} names no database.")
        pytest.skip(f"needs PostgreSQL with pgvector; name one in {TEST_DATABASE_ENV}")
    database = PostgresTestDatabase(url)
    try:
        yield database
    finally:
        database.drop()
