# End-to-end tests

Tests that cross the two deployables, and only those.

- `test_build_then_answer.py` builds an index from the fixture pages with the index builder, then asks the answering engine's search tool a question only one page answers. It passes only if the two agree on the embedding settings, the document fields, and the collection.
- `test_package_isolation.py` checks the structure's rules against the source and the lock file: neither deployable imports the other, only the index talks to Firestore and the embedding service, the embedding model and size are defined once, and the answering engine's locked dependencies include nothing from the scraper.

Everything runs offline against an in-memory Firestore (`owe_index.stores.firestore_fake`) and a fake embedder (`owe_index.testing`).
