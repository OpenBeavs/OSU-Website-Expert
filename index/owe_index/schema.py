"""What a search returns and what the index remembers about each page.

How a store lays these out (Firestore's document fields and IDs, a future
PostgreSQL table) belongs to that store, in ``stores/``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SearchHit:
    """One passage returned by a search."""

    text: str
    url: str
    title: str


@dataclass(frozen=True)
class PageState:
    """What the index last stored for a page.

    ``index_fingerprint`` names the embedding and chunking settings the page
    was indexed with. A page counts as unchanged only when both its content
    hash and the fingerprint match, so changing those settings re-indexes it.
    """

    url: str
    content_hash: str
    index_fingerprint: str
    chunk_count: int = 0
    last_indexed: str = ""
    # Weekly crawls in a row that did not reach the page, or could not fetch it.
    missed_sweeps: int = 0
