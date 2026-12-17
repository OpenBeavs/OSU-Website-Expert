"""Retrieve: embed the question and take the nearest passages.

The question is embedded with the index's own embedder and the search goes
through the index's read-only interface, so this step cannot embed with a
different model than the pages were, and cannot write.
"""

from __future__ import annotations

from owe_index import Embedder, IndexReader, SearchHit

TOP_K = 5


def retrieve(
    question: str, *, embedder: Embedder, reader: IndexReader, top_k: int = TOP_K
) -> list[SearchHit]:
    return reader.search(embedder.embed_query(question), top_k)


def source_urls(hits: list[SearchHit]) -> list[str]:
    """Every page the search returned, each URL once, in the order found."""
    return list(dict.fromkeys(hit.url for hit in hits if hit.url))
