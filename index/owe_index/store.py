"""The two sides of the store.

The answering engine is given an ``IndexReader``, which can only search. The
index builder is given an ``IndexWriter``. A change of store is a new
implementation of these two interfaces, in ``stores/``, and nothing else.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from owe_index.schema import PageState, SearchHit


class IndexMismatchError(RuntimeError):
    """The index was built with another embedding model or vector size.

    A question embedded with one model cannot be compared with pages embedded
    with another, so the store refuses to search or write until the index is
    rebuilt.
    """


@dataclass(frozen=True)
class ReplaceResult:
    written: int
    deleted: int


@runtime_checkable
class IndexReader(Protocol):
    def search(self, query_vector: Sequence[float], top_k: int) -> list[SearchHit]: ...


@runtime_checkable
class IndexWriter(Protocol):
    def load_page_states(self) -> dict[str, PageState]:
        """Every indexed page's stored state, keyed by URL."""
        ...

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
        """Make the index hold exactly these chunks for the page, then record its hash."""
        ...

    def remove_page(self, url: str) -> int:
        """Remove a page's passages and its record. Returns the passages removed."""
        ...

    def set_missed_sweeps(self, counts: Mapping[str, int]) -> None:
        """Set, for each indexed page named, the weekly crawls in a row that missed it.

        Replacing a page sets its count back to zero.
        """
        ...

    def record_run(self, run_id: str, summary: Mapping[str, Any]) -> None:
        """Store one index-builder run's summary (what a freshness check reads)."""
        ...

    def recent_runs(self, limit: int = 60) -> list[dict[str, Any]]:
        """The most recently finished runs' summaries, newest first."""
        ...

    def begin_run(self) -> bool:
        """Claim the index for one Index Builder run.

        False means another run holds it, and this one must write nothing.
        """
        ...

    def end_run(self) -> None:
        """Give the index up, so the next run can claim it."""
        ...
