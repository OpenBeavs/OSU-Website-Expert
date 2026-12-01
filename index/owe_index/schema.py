"""Document fields and IDs.

Chunk documents keep the exact shape and IDs the index has had since it was
first built, so code from before and after the restructure reads and replaces
the same documents.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

# -- Chunk documents (collection: IndexSettings.collection) -------------------
FIELD_URL = "url"
FIELD_TITLE = "title"
FIELD_TEXT = "text"
FIELD_LAST_CRAWLED = "last_crawled"
FIELD_URL_HASH = "url_hash"
FIELD_CHUNK_INDEX = "chunk_index"
FIELD_EMBEDDING = "embedding"

CHUNK_FIELDS = (
    FIELD_URL,
    FIELD_TITLE,
    FIELD_TEXT,
    FIELD_LAST_CRAWLED,
    FIELD_URL_HASH,
    FIELD_CHUNK_INDEX,
    FIELD_EMBEDDING,
)

# -- Page-state documents (collection: IndexSettings.pages_collection) --------
PAGE_FIELD_URL = "url"
PAGE_FIELD_CONTENT_HASH = "content_hash"
PAGE_FIELD_FINGERPRINT = "index_fingerprint"
PAGE_FIELD_CHUNK_COUNT = "chunk_count"
PAGE_FIELD_LAST_INDEXED = "last_indexed"


def url_id_prefix(url: str) -> str:
    """Short deterministic prefix for a URL, used in chunk document IDs."""
    return hashlib.md5(url.encode()).hexdigest()[:12]


def chunk_doc_id(url: str, chunk_index: int) -> str:
    """Chunk document ID: ``{md5(url)[:12]}#{chunk_index}``."""
    return f"{url_id_prefix(url)}#{chunk_index}"


def page_doc_id(url: str) -> str:
    """Page-state document ID: the full SHA-256 of the URL."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def chunk_document(
    *,
    url: str,
    title: str,
    text: str,
    chunk_index: int,
    embedding: Any,
    last_crawled: str,
) -> dict[str, Any]:
    """The stored form of one chunk. ``embedding`` is the store's vector value."""
    return {
        FIELD_URL: url,
        FIELD_TITLE: title,
        FIELD_TEXT: text,
        FIELD_LAST_CRAWLED: last_crawled,
        FIELD_URL_HASH: url_id_prefix(url),
        FIELD_CHUNK_INDEX: chunk_index,
        FIELD_EMBEDDING: embedding,
    }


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
