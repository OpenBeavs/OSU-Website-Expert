"""The OWE's knowledge index: the contract both subsystems share.

The Index Builder writes the index through ``IndexWriter`` and the Answering
Engine reads it through ``IndexReader``. Both embed through ``Embedder``, so
pages and questions meet the same model. ``IndexSettings`` says which store
and embedder a deployment uses; their implementations live in ``stores/`` and
``embedders/``, and neither subsystem names one.
"""

from owe_index.config import ConfigError, IndexSettings
from owe_index.embedding import Embedder, EmbeddingError, check_vectors
from owe_index.schema import PageState, SearchHit
from owe_index.store import IndexReader, IndexWriter, ReplaceResult

__all__ = [
    "ConfigError",
    "Embedder",
    "EmbeddingError",
    "IndexReader",
    "IndexSettings",
    "IndexWriter",
    "PageState",
    "ReplaceResult",
    "SearchHit",
    "check_vectors",
]
