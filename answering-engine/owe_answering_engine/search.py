"""The agent's one tool: search the index.

The question is embedded with the index's own embedder and the search goes
through the index's read-only interface, so this module cannot embed with a
different model than the pages were, and cannot write.
"""

from __future__ import annotations

import threading

from owe_index import Embedder, GenAIEmbedder, IndexReader, IndexSettings

_lock = threading.Lock()
_embedder: Embedder | None = None
_reader: IndexReader | None = None


def configure(*, embedder: Embedder | None, reader: IndexReader | None) -> None:
    """Set (or, with ``None``, reset) the embedder and reader. Tests use this."""
    global _embedder, _reader
    with _lock:
        _embedder, _reader = embedder, reader


def _clients() -> tuple[Embedder, IndexReader]:
    """Create the clients on first use, so the container starts without them."""
    global _embedder, _reader
    with _lock:
        if _embedder is None or _reader is None:
            from owe_index.firestore_store import FirestoreIndexReader

            settings = IndexSettings.from_env()
            _embedder = _embedder or GenAIEmbedder(settings.api_key)
            _reader = _reader or FirestoreIndexReader(settings)
        return _embedder, _reader


def search_osu_knowledge(query: str, top_k: int = 5) -> dict:
    """Search the OSU knowledge base for information relevant to the query.

    Embeds the query and performs a semantic vector search against the
    Firestore collection containing chunked content from *.oregonstate.edu.

    Args:
        query: The search query describing what information to find.
        top_k: Number of results to return (1-10). Defaults to 5.

    Returns:
        dict: A dictionary with 'status' and either 'results' (a list of
              matching chunks with text, url, title, and score) or
              'error_message'.
    """
    top_k = max(1, min(top_k, 10))

    try:
        embedder, reader = _clients()
        hits = reader.search(embedder.embed_query(query), top_k)

        if not hits:
            return {
                "status": "no_results",
                "message": "No relevant information found in the OSU knowledge base for this query.",
            }

        return {
            "status": "success",
            "results": [{"text": hit.text, "url": hit.url, "title": hit.title} for hit in hits],
        }

    except Exception as exc:  # noqa: BLE001 - the agent reports the failure to the user
        return {
            "status": "error",
            "error_message": f"Knowledge base search failed: {exc}",
        }
