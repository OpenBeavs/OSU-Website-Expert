"""The OWE's knowledge index: the contract both subsystems share.

The Index Builder writes the index through ``IndexWriter`` and the Answering
Engine reads it through ``IndexReader``. Both embed through ``Embedder``, so
pages and questions meet the same model. The deployment's configuration file
(``config.py``) says which store and embedder it uses, and ``IndexSettings``
opens them; their implementations live in ``stores/`` and
``embedders/``, and neither subsystem names one.
"""

from owe_index.config import ConfigError, DeploymentConfig, IndexSettings, load_config
from owe_index.embedding import Embedder, EmbeddingError, check_vectors
from owe_index.schema import PageState, SearchHit
from owe_index.store import IndexMismatchError, IndexReader, IndexWriter, ReplaceResult
from owe_index.usage import ModelCall, UsageLog, UsageReports

__all__ = [
    "ConfigError",
    "DeploymentConfig",
    "Embedder",
    "EmbeddingError",
    "IndexMismatchError",
    "IndexReader",
    "IndexSettings",
    "IndexWriter",
    "ModelCall",
    "PageState",
    "ReplaceResult",
    "SearchHit",
    "UsageLog",
    "UsageReports",
    "check_vectors",
    "load_config",
]
