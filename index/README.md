# Index

The OWE's knowledge index: chunks of oregonstate.edu pages with their embeddings, each page's content hash, and a record of each index-builder run.

- **Defines:** the contract both subsystems share, at the top of `owe_index/`: `IndexReader` and `IndexWriter` (`store.py`), `SearchHit` and `PageState` (`schema.py`), `Embedder` (`embedding.py`), and the deployment's configuration (`config.py`): `load_config()` reads the configuration file and `IndexSettings` opens the store and embedder it names.
- **Implements:** the store in `owe_index/stores/` (Firestore: the document fields, the document IDs, and the calls that write, delete, and search) and the embedder in `owe_index/embedders/` (Google GenAI: `gemini-embedding-001`, 768 dimensions, written only in `embedders/genai.py`).
- **Used by:** `index-builder/`, which writes through `IndexWriter`, and `answering-engine/`, which reads through `IndexReader`. The reader can only search.
- **Store:** Firestore. A change of store is a new module in `owe_index/stores/` implementing the two interfaces in `owe_index/store.py`, chosen in `owe_index/config.py`; neither subsystem changes.
- **Configuration:** one TOML file per deployment, named by `OWE_CONFIG` (see below). With `OWE_CONFIG` unset: `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, `FIRESTORE_COLLECTION` (default `osu-knowledge`), and optionally `FIRESTORE_PAGES_COLLECTION` and `FIRESTORE_RUNS_COLLECTION`.

## The configuration file

Each deployment has one configuration file. [`deployments/example.toml`](../deployments/example.toml) lists every setting with its default and a comment; copy it, change what the deployment needs, and name the copy in `OWE_CONFIG`. A setting left out takes its default. A misspelled section or setting, a value of the wrong type, or a store or provider this build does not have stops the run with an error that names the file.

| Section | Names | In effect today |
|---|---|---|
| `[store]` | the store (`firestore`), its project and collections | Yes |
| `[embedding]` | the provider (`google-genai`), model, vector size, and the environment variable that carries the key | Yes |
| `[answering]` | the provider and Model that writes the reply | Yes, for Google's models; another provider waits on the Answering Engine's own server (#8) |
| `[page_selection]` | depth limit, page cap, short-page threshold, how sitemaps are used, weekly crawls before a page leaves | `page_cap` only; the rest with the Index Builder's rules (#9) |
| `[retrieval]` | one switch per step of the retrieval order | Read and checked; no step is built yet |
| `[question_log]` | days a question is kept | Read and checked; the question log arrives with the PostgreSQL store (#7) |

The file holds no secret. It names the environment variable that carries each key, and when `[store] project` is empty the project comes from `GCP_PROJECT_ID`.

With a file, the file alone locates the store: `FIRESTORE_COLLECTION` and its two companions are ignored, and the crawler's page cap comes from the file, not `CRAWL_MAX_PAGES`. With `OWE_CONFIG` unset, nothing changes from before the file existed, which is how `etl.yml` and the live service run until the cutover.

Adding an embedder is a module in `owe_index/embedders/` and one entry in `EMBEDDERS` in `config.py`; the file can then name it.

## Collections

| Collection | One document per | Fields |
|---|---|---|
| `osu-knowledge` | chunk; ID `{md5(url)[:12]}#{chunk_index}` | `url`, `title`, `text`, `last_crawled`, `url_hash`, `chunk_index`, `embedding` |
| `osu-knowledge-pages` | indexed page; ID `sha256(url)` | `url`, `content_hash`, `index_fingerprint`, `chunk_count`, `last_indexed` |
| `osu-knowledge-runs` | index-builder run | the run summary: `status`, `scope` (`full`, `limited`, `seeds`), `finished_at`, counts, crawl losses, failures |

The chunk collection's shape and IDs are unchanged from before the restructure, so the existing index stays valid. The other two collections are new and are created by the first real run; they need no index definition. The answering engine never reads them.

A page is skipped when its stored `content_hash` and `index_fingerprint` both match. The fingerprint names the embedding model, vector size, and chunking settings, so changing any of them re-indexes every page on the next run.

## Changing the embedding model or size

Rebuild the whole index before the answering engine uses the new value. The Firestore vector index is fixed at 768 dimensions; a different size needs a new vector index as well. `tests/test_contract.py` pins the default values so the change is deliberate. A configuration file that names another model or size changes the index fingerprint, so the next run re-indexes every page.

## Testing

`owe_index/testing.py` provides `FakeEmbedder`, and `owe_index/stores/firestore_fake.py` provides `FakeFirestoreClient`. Tests in all three packages run the real store classes against them, offline.
