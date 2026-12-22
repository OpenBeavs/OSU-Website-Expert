"""A deployment's configuration: its store, its Models, and its settings.

Each deployment has one configuration file, in TOML, named by the environment
variable ``OWE_CONFIG``. ``deployments/example.toml`` lists every setting with
its default. The file names the store, the Model for each purpose, the
page-selection and retrieval settings, and how long the question log is kept.
It holds no secret: it names the environment variable that carries each key.

The Index Builder and the Answering Engine call ``IndexSettings.from_env()``
and then ``embedder()``, ``reader()``, or ``writer()``. Neither names a
database or a model, so adding a store or an embedder changes this file and
``stores/`` or ``embedders/``, and nothing in either subsystem.

The PostgreSQL store's connection string carries a password, so the file
names the environment variable that holds it (``OWE_DATABASE_URL`` by default).

With ``OWE_CONFIG`` unset, the deployment is the one that runs today:
Firestore and Google GenAI, located by ``GCP_PROJECT_ID``, ``GOOGLE_API_KEY``,
and ``FIRESTORE_COLLECTION``. ``etl.yml`` and the live service run that way
until the cutover.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from owe_index.embedders.genai import GenAIEmbedder
from owe_index.embedding import Embedder
from owe_index.store import IndexReader, IndexWriter
from owe_index.stores.firestore import (
    DEFAULT_COLLECTION,
    FirestoreIndexReader,
    FirestoreIndexWriter,
    FirestoreSettings,
)
from owe_index.stores.postgres import (
    DEFAULT_SCHEMA,
    PostgresIndexReader,
    PostgresIndexWriter,
    PostgresSettings,
    PostgresUsageLog,
)
from owe_index.usage import UsageLog, UsageReports

CONFIG_ENV = "OWE_CONFIG"


class ConfigError(RuntimeError):
    """A required setting is missing, or the configuration file is wrong."""


# ── The file's sections ──────────────────────────────────────────────────────
# One dataclass per table in the file. A field's default is the setting's
# default, and its type is the type the file must give.


@dataclass(frozen=True)
class StoreConfig:
    """``[store]``: where the index lives."""

    kind: str = "firestore"
    # Firestore: the Google Cloud project. Empty means "read GCP_PROJECT_ID".
    project: str = ""
    collection: str = DEFAULT_COLLECTION
    # Empty means "<collection>-pages" and "<collection>-runs".
    pages_collection: str = ""
    runs_collection: str = ""
    # PostgreSQL: the environment variable that carries the connection string,
    # and the schema that holds the OWE's tables.
    url_env: str = "OWE_DATABASE_URL"
    schema: str = DEFAULT_SCHEMA


@dataclass(frozen=True)
class EmbeddingConfig:
    """``[embedding]``: the Model that embeds pages and questions alike."""

    provider: str = "google-genai"
    # Empty and 0 mean the provider's own model and vector size.
    model: str = ""
    dimension: int = 0
    # The environment variable that carries the provider's key.
    api_key_env: str = "GOOGLE_API_KEY"
    # US dollars per million tokens. Left out, question embeddings are logged
    # with no cost, never as free.
    usd_per_million: float | None = None


@dataclass(frozen=True)
class AnsweringConfig:
    """``[answering]``: the Model that scores the passages and writes the reply.

    The code names no Model: the file must name one, and its prices, before
    the Answering Engine answers. The providers are the Answering Engine's
    (``owe_answering_engine.models``): ``azure-openai`` and ``google-genai``.
    """

    provider: str = "azure-openai"
    model: str = ""
    # Azure OpenAI: the deployment's name (empty means the model's name), the
    # environment variable that carries the resource's endpoint, and the API version.
    deployment: str = ""
    endpoint_env: str = "AZURE_OPENAI_ENDPOINT"
    api_version: str = "2024-10-21"
    # The environment variable that carries the key. Empty means the provider's
    # usual one: AZURE_OPENAI_API_KEY or GOOGLE_API_KEY.
    api_key_env: str = ""
    # US dollars per million tokens. Input and output have no default: with
    # either left out the Answering Engine refuses to answer, because a call
    # with no price would count as free. Cached input left out is charged as input.
    input_usd_per_million: float | None = None
    cached_input_usd_per_million: float | None = None
    output_usd_per_million: float | None = None
    # Answering stops while the preceding 24 hours' answering cost is at or above this.
    daily_budget_usd: float = 250.0
    # The address callers reach this deployment at, for the agent card's url.
    # Empty keeps the url in the card as shipped.
    public_url: str = ""


@dataclass(frozen=True)
class PageSelectionConfig:
    """``[page_selection]``: which pages the crawl reaches and the index keeps.

    The defaults are the rules of the Design Brief, "Page selection".
    """

    # Links followed from a seed. None (the key left out) means no limit.
    max_depth: int | None = None
    # A safety stop on the pages one crawl fetches.
    page_cap: int = 5000
    # A page with fewer words has its links followed and stays out of the index.
    short_page_words: int = 150
    # Sitemaps choose the daily run's pages: those whose date changed.
    sitemaps_choose_daily_pages: bool = True
    # Sitemaps are compared with the crawl, as a coverage check in the run record.
    sitemaps_check_coverage: bool = True
    # Weekly crawls in a row before an unlinked or failing page leaves the index.
    weekly_crawls_before_removal: int = 2


@dataclass(frozen=True)
class RetrievalConfig:
    """``[retrieval]``: one switch for each step of the retrieval order.

    All are off by default: passages split by token count, vector search alone.
    """

    # Split passages at headings; start each with the page title and heading path.
    heading_passages: bool = False
    # PostgreSQL full-text search beside the vector search, rankings combined.
    full_text_search: bool = False
    # A Model writes a note placing each passage in its page before embedding.
    passage_notes: bool = False
    # Rerank the passages found, on every question.
    rerank: bool = False


@dataclass(frozen=True)
class QuestionLogConfig:
    """``[question_log]``: the log of questions asked."""

    # Days a question is kept before it is deleted.
    retention_days: int = 90


@dataclass(frozen=True)
class DeploymentConfig:
    """Everything one deployment's configuration file says."""

    store: StoreConfig = field(default_factory=StoreConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    answering: AnsweringConfig = field(default_factory=AnsweringConfig)
    page_selection: PageSelectionConfig = field(default_factory=PageSelectionConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    question_log: QuestionLogConfig = field(default_factory=QuestionLogConfig)
    # The file this was read from; None when no file was given.
    source: Path | None = None

    def as_record(self) -> dict[str, Any]:
        """The settings in the form a run record keeps, naming the file they came from."""
        record = asdict(self)
        record["source"] = str(self.source) if self.source else ""
        return record


# ── What the file may choose from ────────────────────────────────────────────
# Adding a store or an embedder adds its module and one entry here.


def _genai_embedder(embedding: EmbeddingConfig, api_key: str) -> Embedder:
    chosen: dict[str, Any] = {}
    if embedding.model:
        chosen["model"] = embedding.model
    if embedding.dimension:
        chosen["dimension"] = embedding.dimension
    return GenAIEmbedder(api_key, **chosen)


EMBEDDERS: dict[str, Callable[[EmbeddingConfig, str], Embedder]] = {
    "google-genai": _genai_embedder,
}
STORES = ("firestore", "postgres")

# Settings with no default, and the type the file must give.
_KINDS: dict[tuple[str, str], type] = {
    ("page_selection", "max_depth"): int,
    ("embedding", "usd_per_million"): float,
    ("answering", "input_usd_per_million"): float,
    ("answering", "cached_input_usd_per_million"): float,
    ("answering", "output_usd_per_million"): float,
}

# Settings that must be at least this large.
_MINIMUMS = {
    ("embedding", "dimension"): 0,
    ("embedding", "usd_per_million"): 0,
    ("answering", "input_usd_per_million"): 0,
    ("answering", "cached_input_usd_per_million"): 0,
    ("answering", "output_usd_per_million"): 0,
    ("answering", "daily_budget_usd"): 0,
    ("page_selection", "max_depth"): 0,
    ("page_selection", "page_cap"): 1,
    ("page_selection", "short_page_words"): 0,
    ("page_selection", "weekly_crawls_before_removal"): 1,
    ("question_log", "retention_days"): 1,
}


# ── Reading the file ─────────────────────────────────────────────────────────


def _type_name(kind: type) -> str:
    return {bool: "true or false", int: "a whole number", float: "a number", str: "text"}[kind]


def _section(cls: type, name: str, table: Any, where: str) -> Any:
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: [{name}] must be a table of settings.")
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(set(table) - set(known))
    if unknown:
        raise ConfigError(
            f"{where}: [{name}] has no setting named {', '.join(unknown)}. "
            f"It has: {', '.join(known)}."
        )
    values = {}
    for key, value in table.items():
        # A field's type is its default's, unless it has none.
        kind = _KINDS.get((name, key)) or type(known[key].default)
        # bool is a kind of int in Python; a setting that wants a number must
        # not take one. A whole number is a good price or budget.
        accepted = (int, float) if kind is float else (kind,)
        if type(value) not in accepted:
            raise ConfigError(f"{where}: [{name}] {key} must be {_type_name(kind)}, not {value!r}.")
        minimum = _MINIMUMS.get((name, key))
        if minimum is not None and value < minimum:
            raise ConfigError(f"{where}: [{name}] {key} must be at least {minimum}, not {value}.")
        values[key] = float(value) if kind is float else value
    return cls(**values)


def parse_config(data: Mapping[str, Any], source: Path | None = None) -> DeploymentConfig:
    """Check a parsed configuration file and return it, with defaults filled in."""
    where = str(source) if source else "configuration"
    sections = {f.name: f for f in fields(DeploymentConfig) if f.name != "source"}
    unknown = sorted(set(data) - set(sections))
    if unknown:
        raise ConfigError(
            f"{where}: no section named {', '.join(unknown)}. Sections: {', '.join(sections)}."
        )
    config = DeploymentConfig(
        **{
            name: _section(section.default_factory, name, data[name], where)
            for name, section in sections.items()
            if name in data
        },
        source=source,
    )
    if config.store.kind not in STORES:
        raise ConfigError(
            f"{where}: [store] kind is {config.store.kind!r}; this build has: {', '.join(STORES)}."
        )
    if config.embedding.provider not in EMBEDDERS:
        raise ConfigError(
            f"{where}: [embedding] provider is {config.embedding.provider!r}; "
            f"this build has: {', '.join(EMBEDDERS)}."
        )
    return config


def load_config(
    path: str | Path | None = None, env: Mapping[str, str] | None = None
) -> DeploymentConfig:
    """Read the deployment's configuration file.

    The file is ``path``, or the one ``OWE_CONFIG`` names. With neither, every
    setting takes its default and ``source`` is None.
    """
    env = os.environ if env is None else env
    chosen = path or (env.get(CONFIG_ENV) or "").strip()
    if not chosen:
        return DeploymentConfig()
    source = Path(chosen)
    try:
        with source.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        raise ConfigError(f"Cannot read the configuration file {source}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{source} is not valid TOML: {exc}") from exc
    return parse_config(data, source)


# ── Opening what the configuration names ─────────────────────────────────────


@dataclass(frozen=True)
class IndexSettings:
    """Where the index lives, and the key used to embed."""

    store: FirestoreSettings | PostgresSettings
    api_key: str = ""
    config: DeploymentConfig = field(default_factory=DeploymentConfig)

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, require_api_key: bool = True
    ) -> IndexSettings:
        env = os.environ if env is None else env
        config = load_config(env=env)
        chosen = config.store

        if config.source is None:
            # No configuration file: the environment locates the collections,
            # as it did before the file existed.
            collection = (env.get("FIRESTORE_COLLECTION") or "").strip() or chosen.collection
            pages = (env.get("FIRESTORE_PAGES_COLLECTION") or "").strip()
            runs = (env.get("FIRESTORE_RUNS_COLLECTION") or "").strip()
        else:
            collection, pages, runs = (
                chosen.collection,
                chosen.pages_collection,
                chosen.runs_collection,
            )

        postgres = chosen.kind == "postgres"
        project_id = chosen.project or (env.get("GCP_PROJECT_ID") or "").strip()
        url = (env.get(chosen.url_env) or "").strip()
        key_name = config.embedding.api_key_env
        api_key = (env.get(key_name) or "").strip()

        missing = []
        if postgres and not url:
            missing.append(chosen.url_env)
        if not postgres and not project_id:
            missing.append("GCP_PROJECT_ID")
        if require_api_key and not api_key:
            missing.append(key_name)
        if missing:
            raise ConfigError("Missing required environment variable(s): " + ", ".join(missing))

        # The store holds vectors of the size the configured embedder makes.
        embedder = EMBEDDERS[config.embedding.provider](config.embedding, "")
        store: FirestoreSettings | PostgresSettings
        if postgres:
            try:
                store = PostgresSettings(
                    url=url,
                    dimension=embedder.dimension,
                    embedding_model=embedder.model,
                    schema=chosen.schema,
                )
            except ValueError as exc:
                raise ConfigError(f"{config.source}: [store] {exc}") from exc
        else:
            store = FirestoreSettings(
                project_id=project_id,
                dimension=embedder.dimension,
                collection=collection,
                pages_collection=pages or f"{collection}-pages",
                runs_collection=runs or f"{collection}-runs",
            )
        return cls(store=store, api_key=api_key, config=config)

    @property
    def index_name(self) -> str:
        """The Firestore collection or PostgreSQL schema that holds the index."""
        if isinstance(self.store, PostgresSettings):
            return self.store.schema
        return self.store.collection

    def embedder(self) -> Embedder:
        return EMBEDDERS[self.config.embedding.provider](self.config.embedding, self.api_key)

    def reader(self) -> IndexReader:
        if isinstance(self.store, PostgresSettings):
            return PostgresIndexReader(self.store)
        return FirestoreIndexReader(self.store)

    def writer(self) -> IndexWriter:
        if isinstance(self.store, PostgresSettings):
            return PostgresIndexWriter(self.store)
        return FirestoreIndexWriter(self.store)

    def usage_log(self) -> UsageLog:
        """The usage log, which only the PostgreSQL store keeps.

        The Answering Engine cannot enforce its budget without one, so it
        refuses to answer from a store that has none.
        """
        if isinstance(self.store, PostgresSettings):
            return PostgresUsageLog(self.store)
        raise ConfigError(
            "The Firestore store keeps no usage log, so the answering budget cannot be "
            'enforced. Choose the PostgreSQL store: [store] kind = "postgres".'
        )

    def usage_reports(self) -> UsageReports | None:
        """The usage log as the Index Builder uses it, or None on a store that keeps none."""
        if isinstance(self.store, PostgresSettings):
            return PostgresUsageLog(self.store)
        return None
