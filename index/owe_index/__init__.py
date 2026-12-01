"""The OWE's knowledge index: the contract both deployables share.

The index builder writes the index and the answering engine reads it. Both
import the embedding model, the vector size, the document fields, and the
store calls from here, so there is one definition of each.
"""

from owe_index.config import (
    DEFAULT_COLLECTION,
    DISTANCE_MEASURE,
    EMBEDDING_BATCH_SIZE,
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL,
    ConfigError,
    IndexSettings,
)
from owe_index.embedding import Embedder, EmbeddingError, GenAIEmbedder
from owe_index.schema import (
    PageState,
    SearchHit,
    chunk_doc_id,
    chunk_document,
    page_doc_id,
    url_id_prefix,
)
from owe_index.store import IndexReader, IndexWriter, ReplaceResult

__all__ = [
    "DEFAULT_COLLECTION",
    "DISTANCE_MEASURE",
    "EMBEDDING_BATCH_SIZE",
    "EMBEDDING_DIMENSION",
    "EMBEDDING_MODEL",
    "ConfigError",
    "Embedder",
    "EmbeddingError",
    "GenAIEmbedder",
    "IndexReader",
    "IndexSettings",
    "IndexWriter",
    "PageState",
    "ReplaceResult",
    "SearchHit",
    "chunk_doc_id",
    "chunk_document",
    "page_doc_id",
    "url_id_prefix",
]
