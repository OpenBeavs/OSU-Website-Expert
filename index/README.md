# Index

The OWE's knowledge index: chunks of oregonstate.edu pages with their embeddings, each page's content hash, and a record of each index-builder run.

- **Defines:** the contract both subsystems share, at the top of `owe_index/`: `IndexReader` and `IndexWriter` (`store.py`), `SearchHit` and `PageState` (`schema.py`), `Embedder` (`embedding.py`), and the deployment's configuration (`config.py`): `load_config()` reads the configuration file and `IndexSettings` opens the store and embedder it names.
- **Implements:** the stores in `owe_index/stores/` (Firestore: the document fields, the document IDs, and the calls that write, delete, and search; PostgreSQL with pgvector: see below) and the embedder in `owe_index/embedders/` (Google GenAI: `gemini-embedding-001`, 768 dimensions, written only in `embedders/genai.py`).
- **Used by:** `index-builder/`, which writes through `IndexWriter`, and `answering-engine/`, which reads through `IndexReader` and writes the usage log through `UsageLog` (`usage.py`). The reader can only search.
- **Store:** Firestore on the live deployment, until the cutover; PostgreSQL where the configuration file says `kind = "postgres"`. A store is a module in `owe_index/stores/` implementing the two interfaces in `owe_index/store.py`, chosen in `owe_index/config.py`; neither subsystem changes.
- **Configuration:** one TOML file per deployment, named by `OWE_CONFIG` (see below). With `OWE_CONFIG` unset: `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, `FIRESTORE_COLLECTION` (default `osu-knowledge`), and optionally `FIRESTORE_PAGES_COLLECTION` and `FIRESTORE_RUNS_COLLECTION`.

## The configuration file

Each deployment has one configuration file. [`deployments/example.toml`](../deployments/example.toml) lists every setting with its default and a comment; copy it, change what the deployment needs, and name the copy in `OWE_CONFIG`. A setting left out takes its default. A misspelled section or setting, a value of the wrong type, or a store or provider this build does not have stops the run with an error that names the file.

| Section | Names | In effect today |
|---|---|---|
| `[store]` | the store (`firestore` or `postgres`); Firestore's project and collections; PostgreSQL's schema and the environment variable that carries its connection string | Yes |
| `[embedding]` | the provider (`google-genai`), model, vector size, the environment variable that carries the key, and the price used to cost question embeddings | Yes |
| `[answering]` | the provider (`azure-openai` or `google-genai`), the Model, the Azure deployment, the Model's prices, the daily budget, and the card's public address | Yes. The file must name the Model and its input and output prices, or the Answering Engine refuses to answer |
| `[page_selection]` | depth limit, page cap, short-page threshold, how sitemaps are used, weekly crawls before a page leaves | Yes, for every crawl run with a file ([index-builder/README.md](../index-builder/README.md), "Page selection") |
| `[retrieval]` | one switch per step of the retrieval order | Read and checked; no step is built yet |
| `[question_log]` | days a question is kept | Yes: `owe-index-builder usage` deletes older questions each time it runs |

The file holds no secret. It names the environment variable that carries each key, and when `[store] project` is empty the project comes from `GCP_PROJECT_ID`.

With a file, the file alone locates the store: `FIRESTORE_COLLECTION` and its two companions are ignored, and the crawler's page-selection rules come from the file, not from `CRAWL_MAX_PAGES`, `CRAWL_MAX_DEPTH`, and `CRAWL_MIN_WORDS`. With `OWE_CONFIG` unset, nothing changes from before the file existed, which is how `etl.yml` and the live service run until the cutover.

Adding an embedder is a module in `owe_index/embedders/` and one entry in `EMBEDDERS` in `config.py`; the file can then name it.

## Collections

| Collection | One document per | Fields |
|---|---|---|
| `osu-knowledge` | chunk; ID `{md5(url)[:12]}#{chunk_index}` | `url`, `title`, `text`, `last_crawled`, `url_hash`, `chunk_index`, `embedding` |
| `osu-knowledge-pages` | indexed page; ID `sha256(url)` | `url`, `content_hash`, `index_fingerprint`, `chunk_count`, `last_indexed` |
| `osu-knowledge-runs` | index-builder run | the run summary: `status`, `scope` (`full`, `limited`, `seeds`), `finished_at`, counts, crawl losses, failures |

The chunk collection's shape and IDs are unchanged from before the restructure, so the existing index stays valid. The other two collections are new and are created by the first real run; they need no index definition. The answering engine never reads them.

A page is skipped when its stored `content_hash` and `index_fingerprint` both match. The fingerprint names the embedding model, vector size, and chunking settings, so changing any of them re-indexes every page on the next run.

## The PostgreSQL store

`[store] kind = "postgres"` chooses PostgreSQL with the pgvector extension. The connection string is read from the environment variable the file names (`url_env`, by default `OWE_DATABASE_URL`), because it carries a password. Everything sits in one schema (`schema`, by default `owe`), which the Index Builder creates on its first run. The Answering Engine creates nothing and needs only to read.

| Table | One row per | Holds |
|---|---|---|
| `indexes` | index | `state` (`live`, or `building` during a rebuild), `embedding_model`, `dimension` |
| `passages_<n>` | passage of index n; key `(url, chunk_index)` | `title`, `text`, `last_crawled`, `embedding` |
| `pages_<n>` | page of index n | `content_hash`, `index_fingerprint`, `chunk_count`, `last_indexed` |
| `runs` | Index Builder run | `finished_at`, and the run summary as JSON, with the configuration settings the run ran under |
| `question_log` | question asked | `asked_at`, `question`, `outcome`, `coverage_score`; rows older than the configured retention are deleted |
| `model_calls` | Model call | `called_at`, `purpose`, `provider`, `model`, the three token counts, `cost_usd` (empty when no price is configured), `estimated`; kept when its question is deleted |

What it does that Firestore does not (Design Brief, "Running at the same time"):

- **A page is replaced in one transaction.** A question asked during a refresh sees each page's old passages or its new ones, never a mixture, and never waits.
- **A rebuild writes a second index beside the live one.** `PostgresIndexWriter(settings, rebuild=True)` writes an index in state `building`, resuming one already under way. `switch_to_rebuilt()` makes it live and drops the old one in one transaction; it refuses an index with no pages. `discard_rebuild()` drops the index being built. No command calls these yet: which command starts a rebuild, and what must pass before the switch, are not yet designed.
- **Two runs never write at once.** `begin_run()` takes a PostgreSQL advisory lock for the schema, and a second run is told the index is claimed. The lock belongs to the run's connection, so the server releases it if the run dies.
- **An index knows its embedder.** The reader and the writer refuse an index built with another embedding model or vector size (`IndexMismatchError`), where Firestore would return wrong passages with no error.

The vector index is HNSW with cosine distance, for vectors of up to 2,000 dimensions; a larger index is searched exactly. With pgvector 0.8 or later a search keeps scanning until it has `top_k` passages; with an earlier version a search just after many pages were replaced can return fewer, until PostgreSQL vacuums the table.

## Changing the embedding model or size

Rebuild the whole index before the answering engine uses the new value. The Firestore vector index is fixed at 768 dimensions; a different size needs a new vector index as well. `tests/test_contract.py` pins the default values so the change is deliberate. A configuration file that names another model or size changes the index fingerprint, so the next run re-indexes every page.

## Testing

`owe_index/testing.py` provides `FakeEmbedder`, and `owe_index/stores/firestore_fake.py` provides `FakeFirestoreClient`. Tests in all three packages run the real store classes against them, offline.

`tests/test_store_contract.py` states what every store must do and runs against both. Its PostgreSQL half, and `tests/test_postgres_store.py`, need a PostgreSQL server with pgvector:

```bash
docker run --rm -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres pgvector/pgvector:pg17
OWE_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres uv run pytest index/tests
```

Without `OWE_TEST_DATABASE_URL` they are skipped. Each test works in a schema of its own and drops it. CI starts the container and treats a skipped PostgreSQL test as a failure.
