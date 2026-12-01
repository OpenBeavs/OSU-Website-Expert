# Index

The OWE's knowledge index: chunks of oregonstate.edu pages with their embeddings, each page's content hash, and a record of each index-builder run.

- **Defines:** the embedding model (`gemini-embedding-001`), the vector size (768), the distance measure (cosine), the document fields, the document IDs, and the calls that write, delete, and search. `owe_index/config.py` is the only place the model and size are written.
- **Used by:** `index-builder/`, which writes through `IndexWriter`, and `answering-engine/`, which reads through `IndexReader`. The reader can only search.
- **Store:** Firestore. A change of store is a new implementation of the two interfaces in `owe_index/store.py` and nothing else.
- **Environment:** `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, `FIRESTORE_COLLECTION` (default `osu-knowledge`), and optionally `FIRESTORE_PAGES_COLLECTION` and `FIRESTORE_RUNS_COLLECTION`.

## Collections

| Collection | One document per | Fields |
|---|---|---|
| `osu-knowledge` | chunk; ID `{md5(url)[:12]}#{chunk_index}` | `url`, `title`, `text`, `last_crawled`, `url_hash`, `chunk_index`, `embedding` |
| `osu-knowledge-pages` | indexed page; ID `sha256(url)` | `url`, `content_hash`, `index_fingerprint`, `chunk_count`, `last_indexed` |
| `osu-knowledge-runs` | index-builder run | the run summary: `status`, `scope` (`full`, `limited`, `seeds`), `finished_at`, counts, crawl losses, failures |

The chunk collection's shape and IDs are unchanged from before the restructure, so the existing index stays valid. The other two collections are new and are created by the first real run; they need no index definition. The answering engine never reads them.

A page is skipped when its stored `content_hash` and `index_fingerprint` both match. The fingerprint names the embedding model, vector size, and chunking settings, so changing any of them re-indexes every page on the next run.

## Changing the embedding model or size

Rebuild the whole index before the answering engine uses the new value. The Firestore vector index is fixed at 768 dimensions; a different size needs a new vector index as well. `tests/test_contract.py` pins the current values so the change is deliberate.

## Testing

`owe_index/testing.py` provides `FakeFirestoreClient` and `FakeEmbedder`. Tests in all three packages run the real store classes against them, offline.
