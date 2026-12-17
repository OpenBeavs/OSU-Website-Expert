# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Does

The OSU Website Expert (OWE): an index builder that crawls `*.oregonstate.edu`, chunks the content, embeds it (`gemini-embedding-001`, 768d), and writes it to **Firestore**; and an answering engine, a Google ADK agent that serves that index over the A2A protocol to OpenBeavs.

## Live system: read before changing anything

- The answering engine is **live** on Cloud Run (`osu-rag-agent`, `us-west1`, project `osu-genesis-hub`) and is the expert OpenBeavs demos. It still serves the old name, `…/a2a/osu_rag_agent`, which the OpenBeavs Agent Registry lists. The code now names the agent `osu_website_expert`, so the deployment that first carries the new name, planned as the cutover to Azure, moves the address to `…/a2a/osu_website_expert`: update the Registry entry in the same step, or the OpenBeavs chat loses the OWE. The agent's name, the `agents/osu_website_expert/` folder, and the card's `name`/`url` must always agree: the name is the address.
- The index is the Firestore collection `osu-knowledge`. Tests must never touch it. Use `owe_index.testing` (fake embedder) and `owe_index.stores.firestore_fake` (in-memory Firestore).
- Do not deploy, dispatch workflows, crawl the live site, or write to Firestore unless explicitly asked. `docs/operations.md` has the release and rollback checklist.
- The crawler sends one request at a time to all of `*.oregonstate.edu` (`CRAWL_MAX_DOMAIN_CONCURRENCY=1`, about a second apart), so OSU's firewall never sees a burst from one address. Raise it only after OSU's web team allowlists the crawler.
- The Google Cloud project `osu-genesis-hub` is shared with OpenBeavsV2. Change or retire only the OWE's own resources there.

## Design and the build

The OWE is being rebuilt to run the same containers on Azure, GCP, or a local machine, with nothing at run time depending on GitHub. `docs/architecture/` holds the design it is built to meet: `design-brief.md` (the two subsystems, the settled constraints, the open questions, and the terms it uses), `query-patterns.md` (the questions Q1 to Q17 the Design Brief cites), and the figures, which `docs/architecture/tools/make_diagrams.py` draws from its data (edit the data and rerun; the next run overwrites any image edited by hand). Read the Design Brief before starting a work package. A change to the design goes through a pull request, as a change to code does.

The build runs as five work packages, GitHub issues #6 to #10, one branch each, merged into `main` by pull request. `main` must work after every merge, because `etl.yml` runs `main`'s Index Builder against the live index every day, so Firestore stays the configured store on `main` until the cutover to the new deployment.

## Layout

```
index/owe_index/                    the contract both subsystems share; stores/ and embedders/ implement it
index-builder/owe_index_builder/    scrape/ (crawler), integrate/ (chunk, embed, write), cli.py
index-builder/seeds.txt, exclusions.txt, tools/visualize.py
answering-engine/owe_answering_engine/   the agent and its search tool
answering-engine/agents/osu_website_expert/   what `adk api_server --a2a` serves (agent.json is the card)
answering-engine/deploy/                 deploy.py, cloudbuild.yaml
tests/end-to-end/                   build an index from fixtures, then answer from it; isolation rules
deployments/example.toml            a deployment's configuration file, every setting at its default
docs/operations.md                  the live Google Cloud deployment: release and rollback
docs/architecture/                  the design set: Design Brief, query patterns, figures
```

Rules (enforced by `tests/end-to-end/test_package_isolation.py`):

- `EMBEDDING_MODEL` and `EMBEDDING_DIMENSION` exist only in `index/owe_index/embedders/genai.py`.
- Neither subsystem imports `owe_index.stores` or `owe_index.embedders`; `IndexSettings` opens the store and embedder.
- Only `owe_index` imports Firestore or psycopg, or calls the embedding API.
- `owe_index_builder` and `owe_answering_engine` never import each other.
- The answering engine uses `IndexReader` (search only). Only the index builder uses `IndexWriter`.

## Commands

```bash
uv sync --all-packages                 # install exactly what uv.lock pins
uv run pytest                          # offline; no credentials
uv run pytest -m network               # the one test that downloads the tiktoken table
uv run ruff check . && uv run ruff format --check .

# Index builder (config from env; load a file with `uv run --env-file .env ...`;
# OWE_CONFIG=<file>.toml names a deployment's configuration file)
uv run owe-index-builder integrate --source crawl --dry-run   # embeds/writes nothing, no credentials
uv run owe-index-builder integrate --source crawl             # WRITES the index
uv run owe-index-builder integrate --source seeds             # WRITES the index (seed URLs only)
uv run owe-index-builder crawl                                # requests pages from the LIVE site
uv run owe-index-builder run                                  # crawl + integrate
uv run owe-index-builder freshness                            # read-only; exit 1 unless a FULL refresh succeeded recently
uv run python index-builder/tools/visualize.py --no-open      # graph.html from discovered_urls.json

# Answering engine (the container's command)
uv run --env-file .env adk api_server --a2a --no_use_local_storage --port 8080 answering-engine/agents

# Deploy (plan only unless --execute; never sets env vars, IAM, or traffic)
python answering-engine/deploy/deploy.py
```

Exit codes of `integrate`/`run`: 0 ok, 1 failed, 2 partial (`owe_index_builder/integrate/summary.py`). A run that finds another run holding the index writes nothing, is recorded as `skipped`, and exits 0; `freshness` passes over skipped runs. `run` claims the index before it crawls. `RunSummary.exit_code()` is the only place the outcome is decided; never adjust the code after the fact. Crawl failures count toward the failure rate. Each run records a scope (`full`, `limited`, `seeds`); only `full` runs count as refreshing the index.

## Architecture

### Index (`index/owe_index/`)

The top level is the contract both subsystems share; each implementation sits one level down.

- `store.py`: `IndexReader` (search only) and `IndexWriter` (`replace_page`, `load_page_states`, `record_run`, `recent_runs`, and `begin_run`/`end_run`, which claim the index for one run), and `IndexMismatchError`.
- `schema.py`: `SearchHit` and `PageState`.
- `embedding.py`: the `Embedder` protocol (`model`, `dimension`, `embed_documents`, `embed_query`), used for pages and questions alike, and `check_vectors`.
- `config.py`: the deployment's configuration file, TOML, named by `OWE_CONFIG` (`load_config()` returns a `DeploymentConfig`; `deployments/example.toml` lists every setting at its default; a misspelled setting is an error). `IndexSettings.from_env()` reads it and its `embedder()`, `reader()`, and `writer()` are the only place a store or embedder is chosen. With `OWE_CONFIG` unset, as in `etl.yml` and the live service, `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, and `FIRESTORE_COLLECTION` locate Firestore as before. Of the page-selection settings only `page_cap` reaches the crawler so far; the retrieval and question-log settings are read and checked, and nothing uses them yet.
- `stores/firestore.py`: `FirestoreSettings`; chunk fields `{url, title, text, last_crawled, url_hash, chunk_index, embedding}`; chunk ID `{md5(url)[:12]}#{chunk_index}` (unchanged from the original pipeline); page-state ID `sha256(url)`; `FirestoreIndexReader.search()` (cosine `find_nearest`) and `FirestoreIndexWriter`. `replace_page` writes new chunks, deletes leftovers, then stores the page hash last.
- `embedders/genai.py`: `GenAIEmbedder` and its default model constants (`gemini-embedding-001`, 768 dimensions), which the configuration file's `[embedding]` can override; refuses vectors of any other size than the one it was given.
- Collections: `osu-knowledge` (chunks), `osu-knowledge-pages` (hashes), `osu-knowledge-runs` (run summaries).
- `stores/postgres.py`: the PostgreSQL store with pgvector, chosen by `[store] kind = "postgres"`; the connection string comes from the environment variable the file names (`OWE_DATABASE_URL`). One schema (`owe`): `indexes` (one `live`, at most one `building`, each with its embedding model and vector size), `passages_<n>` and `pages_<n>` per index, `runs`, `question_log`. `replace_page` is one transaction; `PostgresIndexWriter(rebuild=True)` writes a second index beside the live one and `switch_to_rebuilt()` swaps them in one transaction; `begin_run` takes an advisory lock; the reader and writer refuse an index built with another embedder. `PostgresQuestionLog.delete_older_than(days)` enforces the retention. Not yet the store of any deployment: Firestore stays `main`'s until the cutover.
- Store tests: `index/tests/test_store_contract.py` runs against both stores; the PostgreSQL half and `test_postgres_store.py` need `OWE_TEST_DATABASE_URL` (a PostgreSQL with pgvector) and are skipped without it. CI starts one and fails if they are skipped.

### Index builder (`index-builder/owe_index_builder/`)

- `scrape/crawler.py`: parallel BFS, per-domain rate limiting, robots.txt, circuit breaker, optional Playwright fallback. Moved verbatim apart from file paths; excluded from ruff. Writes `discovered_urls.json` (with each page's cleaned text) to the working directory.
- `integrate/sources.py`: `load_crawl_output()` (no re-fetching) and `load_seed_pages()`.
- `integrate/text.py`: `clean_and_extract`, `chunk_text` (tiktoken `cl100k_base`, 512 tokens, 64 overlap).
- `integrate/pipeline.py`: `integrate()`: skip pages whose content hash and index fingerprint match the store; otherwise chunk, embed, `replace_page`. Per-page failures are collected, never raised.
- `integrate/summary.py`: `RunSummary`, exit codes, text/markdown/JSON output.
- `cli.py`: `crawl`, `integrate`, `run`, `freshness`.

### Answering engine (`answering-engine/`)

- `owe_answering_engine/search.py`: `search_osu_knowledge(query, top_k=5)`; clients are created on first use.
- `owe_answering_engine/agent.py`: `root_agent` (`osu_website_expert`); its model is the configuration file's `[answering] model`, or `gemini-2.5-flash` when none is named.
- The container runs `adk api_server --a2a --no_use_local_storage`: sessions stay in memory, because the image's user cannot write `/app/agents`. The contract tests build their app from the Dockerfile's `CMD`, so keep the two in step.
- Pinned to `google-adk==1.31.1` (A2A protocol 0.3.0), the release production was built with. `tests/test_a2a_contract.py` compares the served card with `tests/fixtures/agent_card.json` and sends an OpenBeavs-shaped `message/send` with a scripted model.

### Workflows

- `etl.yml`: timer and manual button only (no push trigger). `INGEST_SOURCE` is `seeds` unless the repo variable `OWE_INGEST_SOURCE=crawl` or the manual input says otherwise.
- `ci.yml`: lock check, ruff, pytest, both image builds, and a container start that checks the agent card and validates the reply to one question with `answering-engine/deploy/check_reply.py`.

## Generated files (gitignored)

`discovered_urls.json`, `graph.html`, `crawl_ctrl.txt`, `ingest_summary.json`. `url_hashes.json` is no longer used; hashes live in the index.
