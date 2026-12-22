"""PostgreSQL implementation of the index store, with pgvector.

The same code runs against a PostgreSQL server on Azure, Google Cloud, AWS, or
a local container. Everything lives in one schema (``owe`` by default):

    indexes        one row per index: its state (``live`` or ``building``), and
                   the embedding model and vector size that built it
    passages_<n>   index n's passages: url, chunk_index, title, text,
                   last_crawled, embedding
    pages_<n>      index n's page records: content hash, index fingerprint, and
                   the weekly crawls in a row that missed the page
    runs           one row per Index Builder run, whichever index it wrote
    question_log   the questions asked, each with its outcome and coverage
                   score, kept for the configured number of days
    model_calls    every Model call, with its purpose, tokens, and cost; kept
                   when its question is deleted. The Index Builder's calls
                   are here too, under the purpose ``ingestion``, with no question
    usage_summaries  one row each time the usage command runs: a summary of
                   the rows above over a period, for the administrators to
                   read. The records it is computed from stay in the two
                   tables above

How the Design Brief's "Running at the same time" is met:

- A refresh replaces a page in one transaction. A reader sees the page's old
  passages or its new ones, never a mixture, and never waits for the write.
- A rebuild writes a second index, in state ``building``, beside the live one.
  ``switch_to_rebuilt`` makes it live and drops the old one in one transaction.
- ``begin_run`` takes a PostgreSQL advisory lock for the schema. A second run
  finds it held and is told so. The lock belongs to the run's connection, so
  the server releases it if the run dies.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from threading import Lock
from typing import Any

from owe_index.embedding import check_vectors
from owe_index.schema import PageState, SearchHit
from owe_index.store import IndexMismatchError, ReplaceResult
from owe_index.usage import (
    BUDGET_PURPOSES,
    OUTCOME_REFUSED_BUDGET,
    BudgetStop,
    ModelCall,
    PurposeTotals,
    UsageTotals,
    check_calls,
)

DEFAULT_SCHEMA = "owe"
STATE_LIVE = "live"
STATE_BUILDING = "building"

# pgvector's HNSW index holds vectors of at most this many dimensions. A larger
# index is searched exactly, row by row.
HNSW_MAX_DIMENSION = 2000

_POOL_SIZE = 10
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]{0,48}")


@dataclass(frozen=True)
class PostgresSettings:
    """Where the index lives in PostgreSQL, and the embedder its vectors come from.

    ``url`` is a connection string and may carry a password, so it is left out
    of the text form. ``dimension`` and ``embedding_model`` are the embedder's:
    the store refuses to write to, or search, an index built with another.
    """

    url: str = field(repr=False)
    dimension: int
    embedding_model: str
    schema: str = DEFAULT_SCHEMA

    def __post_init__(self) -> None:
        if not _SCHEMA_NAME.fullmatch(self.schema):
            raise ValueError(
                f"Schema name {self.schema!r} must be lower-case letters, digits, and "
                "underscores, starting with a letter or underscore."
            )

    def __str__(self) -> str:
        return f"PostgreSQL schema {self.schema}"


class _Database:
    """A pool of connections, opened on first use."""

    def __init__(self, settings: PostgresSettings) -> None:
        self.settings = settings
        self._pool: Any | None = None
        self._lock = Lock()

    def connection(self) -> Any:
        """A connection for one transaction: committed on success, rolled back on error."""
        with self._lock:
            if self._pool is None:
                from psycopg_pool import ConnectionPool  # imported on first use

                self._pool = ConnectionPool(
                    self.settings.url, min_size=1, max_size=_POOL_SIZE, open=True
                )
        return self._pool.connection()

    def close(self) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.close()
                self._pool = None


def _name(settings: PostgresSettings, table: str) -> Any:
    from psycopg import sql

    return sql.Identifier(settings.schema, table)


def _query(text: str, **names: Any) -> Any:
    from psycopg import sql

    return sql.SQL(text).format(**names)


def _vector(values: Sequence[float]) -> str:
    """pgvector's text form of a vector."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _find_index(conn: Any, settings: PostgresSettings, state: str) -> tuple[int, str, int] | None:
    return conn.execute(
        _query(
            "SELECT id, embedding_model, dimension FROM {indexes} WHERE state = %s",
            indexes=_name(settings, "indexes"),
        ),
        (state,),
    ).fetchone()


def _check_embedder(settings: PostgresSettings, state: str, model: str, dimension: int) -> None:
    if (model, dimension) != (settings.embedding_model, settings.dimension):
        raise IndexMismatchError(
            f"The {state} index in {settings} was built with {model} at {dimension} dimensions; "
            f"this deployment is configured for {settings.embedding_model} at "
            f"{settings.dimension}. Rebuild the index before using the new embedder."
        )


class PostgresIndexReader:
    """Search only. This class has no method that writes."""

    def __init__(self, settings: PostgresSettings, *, database: _Database | None = None) -> None:
        self._settings = settings
        self._database = database or _Database(settings)
        self._iterative_scan: bool | None = None  # unknown until the first search

    def _keep_scanning(self, conn: Any) -> None:
        """Have the vector index scan on until it has found ``top_k`` live passages.

        A refresh leaves a page's replaced passages in the vector index until
        PostgreSQL vacuums the table, and an index scan that meets only those
        returns fewer passages than exist. pgvector 0.8 can keep scanning;
        earlier versions cannot, and are left as they are.
        """
        if self._iterative_scan is None:
            row = conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            ).fetchone()
            numbers = re.findall(r"\d+", row[0]) if row else []
            self._iterative_scan = tuple(int(n) for n in numbers[:2]) >= (0, 8)
        if self._iterative_scan:
            conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")

    def search(self, query_vector: Sequence[float], top_k: int) -> list[SearchHit]:
        from psycopg import errors

        settings = self._settings
        if len(query_vector) != settings.dimension:
            raise ValueError(
                f"Query vector has {len(query_vector)} dimensions; "
                f"the index requires {settings.dimension}."
            )
        # The live index is looked up on every search, so a switch to a rebuilt
        # index takes effect on the next question. If the switch lands between
        # the lookup and the search, the old table is gone: look again, once.
        for attempt in (1, 2):
            with self._database.connection() as conn:
                live = _find_index(conn, settings, STATE_LIVE)
                if live is None:
                    return []
                index_id, model, dimension = live
                _check_embedder(settings, STATE_LIVE, model, dimension)
                self._keep_scanning(conn)
                try:
                    rows = conn.execute(
                        _query(
                            "SELECT text, url, title FROM {passages} "
                            "ORDER BY embedding <=> %s::vector LIMIT %s",
                            passages=_name(settings, f"passages_{index_id}"),
                        ),
                        (_vector(query_vector), top_k),
                    ).fetchall()
                except errors.UndefinedTable:
                    if attempt == 2:
                        raise
                    conn.rollback()
                    continue
            return [SearchHit(text=text, url=url, title=title) for text, url, title in rows]
        return []

    def close(self) -> None:
        self._database.close()


class PostgresIndexWriter:
    """Writes passages, page records, and run records. Used only by the Index Builder.

    A writer writes the live index, creating it in an empty database. With
    ``rebuild=True`` it writes the index being built beside the live one,
    starting one if none is under way, so an interrupted rebuild resumes.
    """

    def __init__(
        self,
        settings: PostgresSettings,
        *,
        rebuild: bool = False,
        database: _Database | None = None,
    ) -> None:
        self._settings = settings
        self._database = database or _Database(settings)
        self._rebuild = rebuild
        self._run_lock: Any | None = None
        try:
            self._create_schema()
            self._index_id = self._open_index(STATE_BUILDING if rebuild else STATE_LIVE)
        except BaseException:
            self._database.close()
            raise

    # -- setting up -----------------------------------------------------------

    def _table(self, table: str) -> Any:
        return _name(self._settings, table)

    def _create_schema(self) -> None:
        from psycopg import sql

        schema = sql.Identifier(self._settings.schema)
        with self._database.connection() as conn:
            # Two processes starting together must not both create the tables.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"owe-schema:{self._settings.schema}",),
            )
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.execute(_query("CREATE SCHEMA IF NOT EXISTS {schema}", schema=schema))
            conn.execute(
                _query(
                    "CREATE TABLE IF NOT EXISTS {indexes} ("
                    " id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
                    " state text NOT NULL UNIQUE CHECK (state IN ('live', 'building')),"
                    " embedding_model text NOT NULL,"
                    " dimension integer NOT NULL,"
                    " created_at timestamptz NOT NULL DEFAULT now())",
                    indexes=self._table("indexes"),
                )
            )
            conn.execute(
                _query(
                    "CREATE TABLE IF NOT EXISTS {runs} ("
                    " run_id text PRIMARY KEY,"
                    " finished_at timestamptz,"
                    " summary jsonb NOT NULL)",
                    runs=self._table("runs"),
                )
            )
            conn.execute(
                _query(
                    "CREATE INDEX IF NOT EXISTS runs_finished_at ON {runs} (finished_at DESC)",
                    runs=self._table("runs"),
                )
            )
            conn.execute(
                _query(
                    "CREATE TABLE IF NOT EXISTS {log} ("
                    " id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
                    " asked_at timestamptz NOT NULL DEFAULT now(),"
                    " question text NOT NULL,"
                    " outcome text NOT NULL DEFAULT '',"
                    " coverage_score smallint)",
                    log=self._table("question_log"),
                )
            )
            conn.execute(
                _query(
                    "CREATE TABLE IF NOT EXISTS {calls} ("
                    " id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
                    " called_at timestamptz NOT NULL DEFAULT now(),"
                    " question_id bigint REFERENCES {log} (id) ON DELETE SET NULL,"
                    " purpose text NOT NULL,"
                    " provider text NOT NULL,"
                    " model text NOT NULL,"
                    " input_tokens bigint NOT NULL,"
                    " cached_input_tokens bigint NOT NULL,"
                    " output_tokens bigint NOT NULL,"
                    " cost_usd numeric(14, 8),"  # NULL: no price was configured
                    " estimated boolean NOT NULL DEFAULT false)",
                    calls=self._table("model_calls"),
                    log=self._table("question_log"),
                )
            )
            conn.execute(
                _query(
                    "CREATE INDEX IF NOT EXISTS model_calls_called_at ON {calls} (called_at)",
                    calls=self._table("model_calls"),
                )
            )
            conn.execute(
                _query(
                    "CREATE INDEX IF NOT EXISTS question_log_asked_at ON {log} (asked_at)",
                    log=self._table("question_log"),
                )
            )
            conn.execute(
                _query(
                    "CREATE TABLE IF NOT EXISTS {summaries} ("
                    " id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
                    " written_at timestamptz NOT NULL,"
                    " period_start timestamptz NOT NULL,"
                    " period_end timestamptz NOT NULL,"
                    " summary jsonb NOT NULL)",
                    summaries=self._table("usage_summaries"),
                )
            )

    def _open_index(self, state: str) -> int:
        """The index in ``state``, created if there is none."""
        from psycopg import sql

        settings = self._settings
        with self._database.connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"owe-schema:{settings.schema}",),
            )
            found = _find_index(conn, settings, state)
            if found is not None:
                index_id, model, dimension = found
                _check_embedder(settings, state, model, dimension)
                # An index made before pages kept this count gains the column.
                conn.execute(
                    _query(
                        "ALTER TABLE {pages} ADD COLUMN IF NOT EXISTS "
                        "missed_sweeps integer NOT NULL DEFAULT 0",
                        pages=self._table(f"pages_{index_id}"),
                    )
                )
                return index_id

            (index_id,) = conn.execute(
                _query(
                    "INSERT INTO {indexes} (state, embedding_model, dimension) "
                    "VALUES (%s, %s, %s) RETURNING id",
                    indexes=self._table("indexes"),
                ),
                (state, settings.embedding_model, settings.dimension),
            ).fetchone()
            conn.execute(
                _query(
                    "CREATE TABLE {passages} ("
                    " url text NOT NULL,"
                    " chunk_index integer NOT NULL,"
                    " title text NOT NULL,"
                    " text text NOT NULL,"
                    " last_crawled timestamptz NOT NULL,"
                    " embedding vector({dimension}) NOT NULL,"
                    " PRIMARY KEY (url, chunk_index))",
                    passages=self._table(f"passages_{index_id}"),
                    dimension=sql.Literal(settings.dimension),
                )
            )
            if settings.dimension <= HNSW_MAX_DIMENSION:
                conn.execute(
                    _query(
                        "CREATE INDEX ON {passages} USING hnsw (embedding vector_cosine_ops)",
                        passages=self._table(f"passages_{index_id}"),
                    )
                )
            conn.execute(
                _query(
                    "CREATE TABLE {pages} ("
                    " url text PRIMARY KEY,"
                    " content_hash text NOT NULL,"
                    " index_fingerprint text NOT NULL,"
                    " chunk_count integer NOT NULL,"
                    " last_indexed timestamptz NOT NULL,"
                    " missed_sweeps integer NOT NULL DEFAULT 0)",
                    pages=self._table(f"pages_{index_id}"),
                )
            )
            return index_id

    # -- the IndexWriter interface --------------------------------------------

    def load_page_states(self) -> dict[str, PageState]:
        with self._database.connection() as conn:
            rows = conn.execute(
                _query(
                    "SELECT url, content_hash, index_fingerprint, chunk_count, last_indexed, "
                    "missed_sweeps FROM {pages}",
                    pages=self._table(f"pages_{self._index_id}"),
                )
            ).fetchall()
        return {
            url: PageState(
                url=url,
                content_hash=content_hash,
                index_fingerprint=fingerprint,
                chunk_count=chunk_count,
                last_indexed=last_indexed.isoformat(),
                missed_sweeps=missed_sweeps,
            )
            for url, content_hash, fingerprint, chunk_count, last_indexed, missed_sweeps in rows
        }

    def replace_page(
        self,
        *,
        url: str,
        title: str,
        chunks: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        content_hash: str,
        index_fingerprint: str,
    ) -> ReplaceResult:
        check_vectors(embeddings, len(chunks), self._settings.dimension)
        now = datetime.now(UTC)
        passages = self._table(f"passages_{self._index_id}")

        # One transaction: the new passages, the leftovers' removal, and the
        # page record commit together or not at all.
        with self._database.connection() as conn, conn.cursor() as cur:
            cur.execute(
                _query(
                    "DELETE FROM {passages} WHERE url = %s AND chunk_index >= %s",
                    passages=passages,
                ),
                (url, len(chunks)),
            )
            deleted = cur.rowcount
            cur.executemany(
                _query(
                    "INSERT INTO {passages} "
                    "(url, chunk_index, title, text, last_crawled, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s::vector) "
                    "ON CONFLICT (url, chunk_index) DO UPDATE SET title = EXCLUDED.title, "
                    "text = EXCLUDED.text, last_crawled = EXCLUDED.last_crawled, "
                    "embedding = EXCLUDED.embedding",
                    passages=passages,
                ),
                [
                    (url, i, title, text, now, _vector(embedding))
                    for i, (text, embedding) in enumerate(zip(chunks, embeddings, strict=True))
                ],
            )
            cur.execute(
                _query(
                    "INSERT INTO {pages} "
                    "(url, content_hash, index_fingerprint, chunk_count, last_indexed) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (url) DO UPDATE SET content_hash = EXCLUDED.content_hash, "
                    "index_fingerprint = EXCLUDED.index_fingerprint, "
                    "chunk_count = EXCLUDED.chunk_count, last_indexed = EXCLUDED.last_indexed, "
                    "missed_sweeps = 0",
                    pages=self._table(f"pages_{self._index_id}"),
                ),
                (url, content_hash, index_fingerprint, len(chunks), now),
            )
        return ReplaceResult(written=len(chunks), deleted=deleted)

    def remove_page(self, url: str) -> int:
        # One transaction: a search never finds passages of a page with no record.
        with self._database.connection() as conn:
            removed = conn.execute(
                _query(
                    "DELETE FROM {passages} WHERE url = %s",
                    passages=self._table(f"passages_{self._index_id}"),
                ),
                (url,),
            ).rowcount
            conn.execute(
                _query(
                    "DELETE FROM {pages} WHERE url = %s",
                    pages=self._table(f"pages_{self._index_id}"),
                ),
                (url,),
            )
        return removed

    def set_missed_sweeps(self, counts: Mapping[str, int]) -> None:
        if not counts:
            return
        with self._database.connection() as conn, conn.cursor() as cur:
            cur.executemany(
                _query(
                    "UPDATE {pages} SET missed_sweeps = %s WHERE url = %s",
                    pages=self._table(f"pages_{self._index_id}"),
                ),
                [(int(missed), url) for url, missed in counts.items()],
            )

    def record_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        with self._database.connection() as conn:
            conn.execute(
                _query(
                    "INSERT INTO {runs} (run_id, finished_at, summary) "
                    "VALUES (%s, %s::timestamptz, %s) "
                    "ON CONFLICT (run_id) DO UPDATE SET finished_at = EXCLUDED.finished_at, "
                    "summary = EXCLUDED.summary",
                    runs=self._table("runs"),
                ),
                (run_id, summary.get("finished_at") or None, Jsonb(dict(summary))),
            )

    def recent_runs(self, limit: int = 60) -> list[dict[str, Any]]:
        """The most recently finished runs' summaries, newest first."""
        with self._database.connection() as conn:
            rows = conn.execute(
                _query(
                    "SELECT summary FROM {runs} WHERE finished_at IS NOT NULL "
                    "ORDER BY finished_at DESC LIMIT %s",
                    runs=self._table("runs"),
                ),
                (limit,),
            ).fetchall()
        return [summary for (summary,) in rows]

    def begin_run(self) -> bool:
        """Take the schema's advisory lock; False when another run holds it."""
        import psycopg

        if self._run_lock is not None:
            return True
        conn = psycopg.connect(self._settings.url, autocommit=True)
        try:
            (claimed,) = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (self._lock_name(),)
            ).fetchone()
        except BaseException:
            conn.close()
            raise
        if not claimed:
            conn.close()
            return False
        self._run_lock = conn
        return True

    def end_run(self) -> None:
        import psycopg

        conn, self._run_lock = self._run_lock, None
        if conn is not None:
            try:
                conn.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (self._lock_name(),)
                )
            except psycopg.Error:
                pass  # the connection is already gone, and the lock went with it
            finally:
                conn.close()  # closing the connection releases the lock in any case

    def _lock_name(self) -> str:
        return f"owe-index-builder:{self._settings.schema}"

    # -- a rebuild ------------------------------------------------------------

    def switch_to_rebuilt(self) -> None:
        """Make the index this writer built the live one, and drop the old one.

        One transaction: a question is answered from the old index or the new
        one. An index with no pages is refused, so an empty rebuild can never
        replace a working index.
        """
        if not self._rebuild:
            raise RuntimeError("Only a writer opened with rebuild=True can switch indexes.")
        with self._database.connection() as conn:
            (pages,) = conn.execute(
                _query("SELECT count(*) FROM {pages}", pages=self._table(f"pages_{self._index_id}"))
            ).fetchone()
            if pages == 0:
                raise RuntimeError("The rebuilt index holds no pages; the live index stays.")
            old = conn.execute(
                _query(
                    "DELETE FROM {indexes} WHERE state = %s RETURNING id",
                    indexes=self._table("indexes"),
                ),
                (STATE_LIVE,),
            ).fetchone()
            conn.execute(
                _query(
                    "UPDATE {indexes} SET state = %s WHERE id = %s",
                    indexes=self._table("indexes"),
                ),
                (STATE_LIVE, self._index_id),
            )
            if old is not None:
                self._drop_tables(conn, old[0])
        self._rebuild = False  # this writer now writes the live index

    def discard_rebuild(self) -> None:
        """Drop the index being built. The live index is untouched."""
        if not self._rebuild:
            raise RuntimeError("Only a writer opened with rebuild=True can discard a rebuild.")
        with self._database.connection() as conn:
            conn.execute(
                _query("DELETE FROM {indexes} WHERE id = %s", indexes=self._table("indexes")),
                (self._index_id,),
            )
            self._drop_tables(conn, self._index_id)

    def _drop_tables(self, conn: Any, index_id: int) -> None:
        for table in (f"passages_{index_id}", f"pages_{index_id}"):
            conn.execute(_query("DROP TABLE IF EXISTS {table}", table=self._table(table)))

    def close(self) -> None:
        self.end_run()
        self._database.close()


class PostgresUsageLog:
    """The usage log: questions asked, the Model calls made, and what they cost.

    The log holds question text, which a person may fill with personal
    details, so it stays in the OWE's own store, and questions are deleted
    after the configured number of days. Their Model calls are kept, so the
    record of what the OWE spent outlives the questions. The schema is created
    by the Index Builder's writer; this class creates nothing.
    """

    def __init__(self, settings: PostgresSettings, *, database: _Database | None = None) -> None:
        self._settings = settings
        self._database = database or _Database(settings)

    def _table(self, table: str) -> Any:
        return _name(self._settings, table)

    def answering_cost_since(self, since: datetime) -> Decimal:
        with self._database.connection() as conn:
            (total,) = conn.execute(
                _query(
                    "SELECT coalesce(sum(cost_usd), 0) FROM {calls} "
                    "WHERE called_at >= %s AND purpose = ANY(%s)",
                    calls=self._table("model_calls"),
                ),
                (since, list(BUDGET_PURPOSES)),
            ).fetchone()
        return Decimal(total)

    def record(
        self,
        *,
        question: str,
        outcome: str,
        coverage_score: int | None,
        calls: Sequence[ModelCall],
        asked_at: datetime | None = None,
    ) -> None:
        check_calls(calls)
        asked_at = asked_at or datetime.now(UTC)
        # One transaction: a question is never recorded without its calls.
        with self._database.connection() as conn, conn.cursor() as cur:
            (question_id,) = cur.execute(
                _query(
                    "INSERT INTO {log} (asked_at, question, outcome, coverage_score) "
                    "VALUES (%s, %s, %s, %s) RETURNING id",
                    log=self._table("question_log"),
                ),
                (asked_at, question, outcome, coverage_score),
            ).fetchone()
            if calls:
                cur.executemany(
                    _query(
                        "INSERT INTO {calls} (called_at, question_id, purpose, provider, model, "
                        "input_tokens, cached_input_tokens, output_tokens, cost_usd, estimated) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        calls=self._table("model_calls"),
                    ),
                    [
                        (
                            asked_at,
                            question_id,
                            call.purpose,
                            call.provider,
                            call.model,
                            call.input_tokens,
                            call.cached_input_tokens,
                            call.output_tokens,
                            call.cost_usd,
                            call.estimated,
                        )
                        for call in calls
                    ],
                )

    def record_calls(self, calls: Sequence[ModelCall], called_at: datetime | None = None) -> None:
        """Record Model calls that belong to no question: the Index Builder's."""
        check_calls(calls)
        called_at = called_at or datetime.now(UTC)
        with self._database.connection() as conn, conn.cursor() as cur:
            cur.executemany(
                _query(
                    "INSERT INTO {calls} (called_at, question_id, purpose, provider, model, "
                    "input_tokens, cached_input_tokens, output_tokens, cost_usd, estimated) "
                    "VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, %s)",
                    calls=self._table("model_calls"),
                ),
                [
                    (
                        called_at,
                        call.purpose,
                        call.provider,
                        call.model,
                        call.input_tokens,
                        call.cached_input_tokens,
                        call.output_tokens,
                        call.cost_usd,
                        call.estimated,
                    )
                    for call in calls
                ],
            )

    def usage_between(self, start: datetime, end: datetime) -> UsageTotals:
        """What was asked and what was called from ``start`` up to, not including, ``end``."""
        with self._database.connection() as conn:
            questions = conn.execute(
                _query(
                    "SELECT outcome, count(*) FROM {log} "
                    "WHERE asked_at >= %s AND asked_at < %s GROUP BY outcome",
                    log=self._table("question_log"),
                ),
                (start, end),
            ).fetchall()
            purposes = conn.execute(
                _query(
                    "SELECT purpose, count(*), coalesce(sum(input_tokens), 0), "
                    "coalesce(sum(cached_input_tokens), 0), coalesce(sum(output_tokens), 0), "
                    "coalesce(sum(cost_usd), 0), count(*) FILTER (WHERE cost_usd IS NULL) "
                    "FROM {calls} WHERE called_at >= %s AND called_at < %s "
                    "GROUP BY purpose ORDER BY purpose",
                    calls=self._table("model_calls"),
                ),
                (start, end),
            ).fetchall()
            # A stop is a run of refused questions with no other question between them.
            stops = conn.execute(
                _query(
                    "SELECT min(asked_at), max(asked_at), count(*) FROM ("
                    " SELECT asked_at, outcome,"
                    "  row_number() OVER (ORDER BY asked_at, id)"
                    "  - row_number() OVER (PARTITION BY outcome = %s ORDER BY asked_at, id)"
                    "  AS stop"
                    " FROM {log} WHERE asked_at >= %s AND asked_at < %s) AS numbered "
                    "WHERE outcome = %s GROUP BY stop ORDER BY 1",
                    log=self._table("question_log"),
                ),
                (OUTCOME_REFUSED_BUDGET, start, end, OUTCOME_REFUSED_BUDGET),
            ).fetchall()
        return UsageTotals(
            questions={outcome: count for outcome, count in questions},
            purposes=[
                PurposeTotals(
                    purpose=purpose,
                    calls=calls,
                    input_tokens=int(input_tokens),
                    cached_input_tokens=int(cached),
                    output_tokens=int(output_tokens),
                    cost_usd=Decimal(cost),
                    unpriced_calls=unpriced,
                )
                for purpose, calls, input_tokens, cached, output_tokens, cost, unpriced in purposes
            ],
            budget_stops=[BudgetStop(first, last, refused) for first, last, refused in stops],
        )

    def write_summary(
        self,
        summary: Mapping[str, Any],
        *,
        period_start: datetime,
        period_end: datetime,
        written_at: datetime | None = None,
    ) -> None:
        """Keep one usage summary. It summarizes the log; it is not part of it."""
        from psycopg.types.json import Jsonb

        with self._database.connection() as conn:
            conn.execute(
                _query(
                    "INSERT INTO {summaries} (written_at, period_start, period_end, summary) "
                    "VALUES (%s, %s, %s, %s)",
                    summaries=self._table("usage_summaries"),
                ),
                (written_at or datetime.now(UTC), period_start, period_end, Jsonb(dict(summary))),
            )

    def recent_summaries(self, limit: int = 10) -> list[dict[str, Any]]:
        """The usage summaries written most recently, newest first."""
        with self._database.connection() as conn:
            rows = conn.execute(
                _query(
                    "SELECT summary FROM {summaries} ORDER BY period_end DESC, id DESC LIMIT %s",
                    summaries=self._table("usage_summaries"),
                ),
                (limit,),
            ).fetchall()
        return [summary for (summary,) in rows]

    def delete_older_than(self, days: int) -> int:
        """Delete every question asked more than ``days`` days ago; return how many."""
        with self._database.connection() as conn:
            cur = conn.execute(
                _query(
                    "DELETE FROM {log} WHERE asked_at < now() - make_interval(days => %s)",
                    log=self._table("question_log"),
                ),
                (days,),
            )
            return cur.rowcount

    def close(self) -> None:
        self._database.close()
