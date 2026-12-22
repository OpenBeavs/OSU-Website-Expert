"""The deployment's configuration file: defaults, choices, and refusals."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import pytest

from owe_index import ConfigError, DeploymentConfig, IndexSettings, load_config
from owe_index import config as config_module
from owe_index.config import (
    AnsweringConfig,
    EmbeddingConfig,
    PageSelectionConfig,
    QuestionLogConfig,
    RetrievalConfig,
    StoreConfig,
    parse_config,
)
from owe_index.embedders.genai import GenAIEmbedder
from owe_index.testing import FakeEmbedder

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "deployments" / "example.toml"
ENV = {"GCP_PROJECT_ID": "p", "GOOGLE_API_KEY": "k"}


@pytest.fixture
def config_file(tmp_path):
    def write(text: str, name: str = "owe.toml") -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path

    return write


# -- defaults ------------------------------------------------------------------


def test_every_setting_has_the_default_the_design_gives_it():
    config = DeploymentConfig()
    assert config.source is None
    assert config.store == StoreConfig(
        kind="firestore",
        project="",
        collection="osu-knowledge",
        pages_collection="",
        runs_collection="",
    )
    assert config.embedding == EmbeddingConfig(
        provider="google-genai",
        model="",
        dimension=0,
        api_key_env="GOOGLE_API_KEY",
        usd_per_million=None,
    )
    # The code names no answering Model and no price: a deployment must give both.
    assert config.answering == AnsweringConfig(
        provider="azure-openai",
        model="",
        deployment="",
        endpoint_env="AZURE_OPENAI_ENDPOINT",
        api_version="2024-10-21",
        api_key_env="",
        input_usd_per_million=None,
        cached_input_usd_per_million=None,
        output_usd_per_million=None,
        daily_budget_usd=250.0,
        public_url="",
    )
    # Design Brief, "Page selection": no depth limit, a cap of 5,000, 150 words,
    # sitemaps for the daily run and the coverage check, two weekly crawls.
    assert config.page_selection == PageSelectionConfig(
        max_depth=None,
        page_cap=5000,
        short_page_words=150,
        sitemaps_choose_daily_pages=True,
        sitemaps_check_coverage=True,
        weekly_crawls_before_removal=2,
    )
    # Each retrieval step is an addition, so each starts off.
    assert config.retrieval == RetrievalConfig(
        heading_passages=False, full_text_search=False, passage_notes=False, rerank=False
    )
    assert config.question_log == QuestionLogConfig(retention_days=90)


def test_no_file_means_the_defaults():
    assert load_config(env={}) == DeploymentConfig()
    assert load_config(env={"OWE_CONFIG": "  "}) == DeploymentConfig()


def test_the_example_file_lists_every_setting_at_its_default():
    import tomllib

    data = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
    config = load_config(EXAMPLE)
    assert config.source == EXAMPLE
    for section in fields(DeploymentConfig):
        if section.name == "source":
            continue
        assert getattr(config, section.name) == getattr(DeploymentConfig(), section.name)
        named = set(data[section.name])
        # A setting with no default has no value TOML can write, so the example
        # shows it commented out.
        text = EXAMPLE.read_text(encoding="utf-8")
        for setting in fields(section.default_factory):
            if setting.default is None:
                assert setting.name not in named
                assert f"\n# {setting.name} = " in text, setting.name
            else:
                assert setting.name in named, f"[{section.name}] {setting.name}"


def test_a_file_changes_only_what_it_names(config_file):
    config = load_config(config_file("[page_selection]\nmax_depth = 4\npage_cap = 10000\n"))
    assert config.page_selection.max_depth == 4
    assert config.page_selection.page_cap == 10000
    assert config.page_selection.short_page_words == 150
    assert config.embedding == EmbeddingConfig()


def test_each_setting_can_be_set(config_file):
    config = load_config(
        config_file(
            """
            [store]
            project = "my-project"
            collection = "trial"
            pages_collection = "trial-p"
            runs_collection = "trial-r"
            [embedding]
            model = "another-model"
            dimension = 1536
            api_key_env = "EMBEDDING_KEY"
            [answering]
            model = "an-answering-model"
            [page_selection]
            max_depth = 0
            page_cap = 1
            short_page_words = 0
            sitemaps_choose_daily_pages = false
            sitemaps_check_coverage = false
            weekly_crawls_before_removal = 3
            [retrieval]
            heading_passages = true
            full_text_search = true
            passage_notes = true
            rerank = true
            [question_log]
            retention_days = 30
            """
        )
    )
    assert config.store == StoreConfig("firestore", "my-project", "trial", "trial-p", "trial-r")
    assert config.embedding == EmbeddingConfig(
        "google-genai", "another-model", 1536, "EMBEDDING_KEY"
    )
    assert config.answering.model == "an-answering-model"
    assert config.page_selection == PageSelectionConfig(0, 1, 0, False, False, 3)
    assert config.retrieval == RetrievalConfig(True, True, True, True)
    assert config.question_log.retention_days == 30


# -- refusals ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[page_selection]\npage_cpa = 10\n", r"\[page_selection\] has no setting named page_cpa"),
        ("[crawl]\npage_cap = 10\n", "no section named crawl"),
        ("page_selection = 5\n", r"\[page_selection\] must be a table"),
        ("[page_selection]\npage_cap = '5000'\n", "page_cap must be a whole number"),
        ("[page_selection]\npage_cap = true\n", "page_cap must be a whole number"),
        ("[page_selection]\npage_cap = 0\n", "page_cap must be at least 1"),
        ("[page_selection]\nmax_depth = -1\n", "max_depth must be at least 0"),
        ("[page_selection]\nmax_depth = 'none'\n", "max_depth must be a whole number"),
        ("[page_selection]\nweekly_crawls_before_removal = 0\n", "must be at least 1"),
        ("[retrieval]\nrerank = 1\n", "rerank must be true or false"),
        ("[question_log]\nretention_days = 0\n", "retention_days must be at least 1"),
        ("[embedding]\nmodel = 3\n", "model must be text"),
        ("[embedding]\ndimension = -5\n", "dimension must be at least 0"),
        ("[answering]\ninput_usd_per_million = '0.40'\n", "must be a number"),
        ("[answering]\ninput_usd_per_million = true\n", "must be a number"),
        ("[answering]\noutput_usd_per_million = -1.6\n", "must be at least 0"),
        ("[answering]\ndaily_budget_usd = -1\n", "must be at least 0"),
        ("[embedding]\nusd_per_million = 'free'\n", "must be a number"),
        ("[store]\nkind = 'mongo'\n", "kind is 'mongo'; this build has: firestore"),
        (
            "[embedding]\nprovider = 'nobody'\n",
            "provider is 'nobody'; this build has: google-genai",
        ),
        ("[store\n", "is not valid TOML"),
    ],
)
def test_a_wrong_file_is_refused_with_the_reason(config_file, text, message):
    path = config_file(text)
    with pytest.raises(ConfigError, match=message) as error:
        load_config(path)
    assert str(path) in str(error.value)  # the administrator is told which file


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="Cannot read the configuration file"):
        load_config(env={"OWE_CONFIG": str(tmp_path / "absent.toml")})


def test_parsed_data_needs_no_file():
    assert parse_config({"question_log": {"retention_days": 7}}).question_log.retention_days == 7


# -- what the settings open ----------------------------------------------------


def test_two_configurations_choose_different_embedders_with_no_code_change(config_file):
    # Issue #6's "done when", the embedder half. The page-cap half is in
    # index-builder/tests/test_configuration.py.
    first = config_file("[embedding]\n", "first.toml")
    second = config_file(
        '[embedding]\nmodel = "another-embedding-model"\ndimension = 1536\n'
        'api_key_env = "OTHER_KEY"\n',
        "second.toml",
    )

    one = IndexSettings.from_env({**ENV, "OWE_CONFIG": str(first)})
    two = IndexSettings.from_env(
        {"GCP_PROJECT_ID": "p", "OTHER_KEY": "k2", "OWE_CONFIG": str(second)}
    )

    a, b = one.embedder(), two.embedder()
    assert (a.model, a.dimension) == ("gemini-embedding-001", 768)
    assert (b.model, b.dimension) == ("another-embedding-model", 1536)
    assert (one.api_key, two.api_key) == ("k", "k2")
    # The store holds vectors of the size its embedder makes.
    assert (one.store.dimension, two.store.dimension) == (768, 1536)


def test_the_configured_model_and_size_are_what_the_embedder_sends(config_file):
    from types import SimpleNamespace

    class Client:
        def __init__(self):
            self.models, self.calls = self, []

        def embed_content(self, *, model, contents, config):
            self.calls.append((model, config))
            return SimpleNamespace(
                embeddings=[SimpleNamespace(values=[0.0] * 1536) for _ in contents]
            )

    client = Client()
    embedder = GenAIEmbedder(model="another-embedding-model", dimension=1536, client=client)
    assert len(embedder.embed_query("question")) == 1536
    assert client.calls == [("another-embedding-model", {"output_dimensionality": 1536})]


def test_a_new_provider_is_one_entry_and_the_file_can_then_name_it(config_file, monkeypatch):
    monkeypatch.setitem(
        config_module.EMBEDDERS,
        "bag-of-words",
        lambda embedding, api_key: FakeEmbedder(embedding.dimension or 64),
    )
    path = config_file('[embedding]\nprovider = "bag-of-words"\ndimension = 32\n')
    settings = IndexSettings.from_env({**ENV, "OWE_CONFIG": str(path)})
    assert isinstance(settings.embedder(), FakeEmbedder)
    assert settings.store.dimension == 32
    assert isinstance(IndexSettings.from_env(ENV).embedder(), GenAIEmbedder)


def test_the_file_locates_the_store_and_the_environment_no_longer_does(config_file):
    path = config_file('[store]\nproject = "file-project"\ncollection = "trial"\n')
    settings = IndexSettings.from_env(
        {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k", "FIRESTORE_COLLECTION": "ignored"}
    )
    assert settings.store.project_id == "file-project"
    assert settings.store.collection == "trial"
    assert settings.store.pages_collection == "trial-pages"
    assert settings.store.runs_collection == "trial-runs"


def test_without_a_file_the_environment_locates_the_store_as_before():
    # What etl.yml and the live service set today.
    settings = IndexSettings.from_env({**ENV, "FIRESTORE_COLLECTION": "osu-knowledge"})
    assert settings.config.source is None
    assert settings.store.project_id == "p"
    assert settings.store.collection == "osu-knowledge"
    assert settings.store.dimension == 768
    assert isinstance(settings.embedder(), GenAIEmbedder)


def test_a_missing_key_is_named_by_the_variable_the_file_chose(config_file):
    path = config_file('[embedding]\napi_key_env = "EMBEDDING_KEY"\n')
    with pytest.raises(ConfigError, match="GCP_PROJECT_ID, EMBEDDING_KEY"):
        IndexSettings.from_env({"OWE_CONFIG": str(path)})


# -- the PostgreSQL store ------------------------------------------------------


def test_a_file_can_choose_the_postgresql_store(config_file):
    from owe_index.stores.postgres import PostgresIndexReader, PostgresSettings

    path = config_file('[store]\nkind = "postgres"\n')
    settings = IndexSettings.from_env(
        {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k", "OWE_DATABASE_URL": "postgresql://h/db"}
    )
    assert settings.store == PostgresSettings(
        url="postgresql://h/db",
        dimension=768,
        embedding_model="gemini-embedding-001",
        schema="owe",
    )
    assert settings.index_name == "owe"
    # The reader connects on its first search, so opening it needs no server.
    assert isinstance(settings.reader(), PostgresIndexReader)


def test_the_file_names_the_variable_that_carries_the_connection_string(config_file):
    path = config_file('[store]\nkind = "postgres"\nurl_env = "READER_URL"\nschema = "trial"\n')
    env = {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k"}
    with pytest.raises(ConfigError, match="Missing required environment variable.*READER_URL"):
        IndexSettings.from_env(env)

    settings = IndexSettings.from_env({**env, "READER_URL": "postgresql://reader@h/db"})
    assert (settings.store.url, settings.store.schema) == ("postgresql://reader@h/db", "trial")
    # PostgreSQL needs no Google Cloud project.
    assert "GCP_PROJECT_ID" not in env


def test_the_store_is_built_for_the_embedder_the_file_names(config_file):
    path = config_file(
        '[store]\nkind = "postgres"\n[embedding]\nmodel = "another-model"\ndimension = 1536\n'
    )
    settings = IndexSettings.from_env(
        {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k", "OWE_DATABASE_URL": "postgresql://h/db"}
    )
    assert (settings.store.embedding_model, settings.store.dimension) == ("another-model", 1536)


def test_a_schema_name_postgresql_would_not_take_plainly_is_refused(config_file):
    path = config_file('[store]\nkind = "postgres"\nschema = "My Schema"\n')
    with pytest.raises(ConfigError, match="Schema name"):
        IndexSettings.from_env(
            {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k", "OWE_DATABASE_URL": "postgresql://h"}
        )


def test_firestore_stays_the_store_when_the_file_names_none(config_file):
    settings = IndexSettings.from_env({**ENV, "OWE_CONFIG": str(config_file("[embedding]\n"))})
    assert settings.index_name == "osu-knowledge"
    assert IndexSettings.from_env(ENV).index_name == "osu-knowledge"


def test_a_run_record_can_name_the_settings(config_file):
    path = config_file("[page_selection]\npage_cap = 200\n")
    record = load_config(path).as_record()
    assert record["source"] == str(path)
    assert record["page_selection"]["page_cap"] == 200
    assert record["page_selection"]["max_depth"] is None
    assert record["question_log"] == {"retention_days": 90}
    assert set(record) == {
        "store", "embedding", "answering", "page_selection", "retrieval", "question_log", "source",
    }  # fmt: skip
    import json

    json.dumps(record)  # a store must be able to keep it


# -- the answering Model, its prices, and the budget ---------------------------


def test_the_file_names_the_answering_model_its_prices_and_the_budget(config_file):
    config = load_config(
        config_file(
            """
            [answering]
            provider = "azure-openai"
            model = "gpt-4.1-mini"
            deployment = "owe-eval"
            endpoint_env = "OWE_ENDPOINT"
            api_version = "2025-01-01"
            api_key_env = "OWE_KEY"
            input_usd_per_million = 0.40
            cached_input_usd_per_million = 0.10
            output_usd_per_million = 1.60
            daily_budget_usd = 100
            public_url = "https://owe.example.org"
            [embedding]
            usd_per_million = 0.15
            """
        )
    )
    assert config.answering == AnsweringConfig(
        "azure-openai", "gpt-4.1-mini", "owe-eval", "OWE_ENDPOINT", "2025-01-01", "OWE_KEY",
        0.40, 0.10, 1.60, 100.0, "https://owe.example.org",
    )  # fmt: skip
    assert config.embedding.usd_per_million == 0.15
    # A whole number is a good price or budget, and is kept as a number of dollars.
    assert isinstance(config.answering.daily_budget_usd, float)


def test_a_price_left_out_is_absent_not_zero(config_file):
    config = load_config(config_file('[answering]\nmodel = "m"\n'))
    assert config.answering.input_usd_per_million is None
    assert config.answering.output_usd_per_million is None
    assert config.embedding.usd_per_million is None
    # A price of zero has to be written down to be a price of zero.
    free = load_config(config_file("[answering]\ninput_usd_per_million = 0\n", "free.toml"))
    assert free.answering.input_usd_per_million == 0.0


def test_only_the_postgresql_store_keeps_a_usage_log(config_file):
    from owe_index.stores.postgres import PostgresUsageLog

    with pytest.raises(ConfigError, match='keeps no usage log.*kind = "postgres"'):
        IndexSettings.from_env(ENV).usage_log()

    path = config_file('[store]\nkind = "postgres"\n')
    settings = IndexSettings.from_env(
        {"OWE_CONFIG": str(path), "GOOGLE_API_KEY": "k", "OWE_DATABASE_URL": "postgresql://h/db"}
    )
    assert isinstance(settings.usage_log(), PostgresUsageLog)
