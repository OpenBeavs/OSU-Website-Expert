# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Does

The OSU Website Expert (OWE): an index builder that crawls `*.oregonstate.edu`, chunks the content, embeds it (`gemini-embedding-001`, 768d), and writes it to **Firestore**; and an answering engine, a Google ADK agent that serves that index over the A2A protocol to OpenBeavs.

## Live system: read before changing anything

- The answering engine is **live** on Cloud Run (`osu-rag-agent`, `us-west1`, project `osu-genesis-hub`) and is the expert OpenBeavs demos. That revision is the earlier ADK engine on Firestore, deployed by hand; the engine in this repository cannot replace it there, because it needs the PostgreSQL store (`deploy.py` stops for that reason). The live service still serves the old name, `…/a2a/osu_rag_agent`, which the OpenBeavs Agent Registry lists. The code names the agent `osu_website_expert`, so the deployment that first carries the new name, planned as the cutover to Azure, moves the address to `…/a2a/osu_website_expert`: update the Registry entry in the same step, or the OpenBeavs chat loses the OWE. The agent's name (`AGENT_NAME` in `server.py`), its address, and the card's `name`/`url` must always agree: the name is the address.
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
answering-engine/owe_answering_engine/   server.py (A2A), workflow.py (the five steps), models/ (providers), pricing.py, agent_card.json
answering-engine/deploy/                 deploy.py, cloudbuild.yaml
tests/end-to-end/                   build an index from fixtures, then answer from it; isolation rules
deployments/example.toml            a deployment's configuration file, every setting at its default
deployments/development.toml        PostgreSQL + Azure OpenAI (GPT-4.1 mini); its prices are PROVISIONAL
docs/operations.md                  the live Google Cloud deployment: release and rollback
docs/architecture/                  the design set: Design Brief, query patterns, figures
```

Rules (enforced by `tests/end-to-end/test_package_isolation.py`):

- `EMBEDDING_MODEL` and `EMBEDDING_DIMENSION` exist only in `index/owe_index/embedders/genai.py`.
- Neither subsystem imports `owe_index.stores` or `owe_index.embedders`; `IndexSettings` opens the store and embedder.
- Only `owe_index` imports Firestore or psycopg, or calls the embedding API. Google GenAI is imported in one more file, the answering Model's provider (`owe_answering_engine/models/genai.py`).
- The Answering Engine's code names no Model; the configuration file does. It imports no agent framework.
- `owe_index_builder` and `owe_answering_engine` never import each other.
- The answering engine uses `IndexReader` (search only) and `UsageLog`. Only the index builder uses `IndexWriter`.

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
OWE_CONFIG=<file>.toml uv run owe-index-builder run --mode weekly   # LIVE site; whole crawl, then REMOVES pages found gone
OWE_CONFIG=<file>.toml uv run owe-index-builder run --mode daily    # LIVE site; pages whose sitemap date changed
uv run owe-index-builder run --scope https://advantage.oregonstate.edu/ip-licensing   # LIVE site; one subtree
OWE_CONFIG=<file>.toml uv run owe-index-builder usage               # writes the usage summary; DELETES questions past retention
uv run owe-index-builder freshness                            # read-only; exit 1 unless a FULL refresh succeeded recently
uv run python index-builder/tools/visualize.py --no-open      # graph.html from discovered_urls.json

# Answering engine (the container's command, plus a configuration file)
OWE_CONFIG=deployments/development.toml uv run --env-file .env owe-answering-engine --port 8080
OWE_CONFIG=deployments/development.toml uv run --env-file .env owe-answering-engine ask "..."   # one question; CALLS THE PAID MODEL

# Deploy to Cloud Run (plan only unless --execute; never sets env vars, IAM, or traffic;
# stops on the live service as it is set up today, which has no OWE_CONFIG)
python answering-engine/deploy/deploy.py
```

Exit codes of `integrate`/`run`: 0 ok, 1 failed, 2 partial (`owe_index_builder/integrate/summary.py`). A run that finds another run holding the index writes nothing, is recorded as `skipped`, and exits 0; `freshness` passes over skipped runs. `run` claims the index before it crawls. `RunSummary.exit_code()` is the only place the outcome is decided; never adjust the code after the fact. Crawl failures count toward the failure rate. Each run records a scope (`full`, `daily`, `limited`, `seeds`); only `full` and `daily` runs count as refreshing the index. Under a configuration file a crawl that reaches the page cap with pages still queued is failed, and a daily run with no changed page is ok.

## Architecture

### Index (`index/owe_index/`)

The top level is the contract both subsystems share; each implementation sits one level down.

- `store.py`: `IndexReader` (search only) and `IndexWriter` (`replace_page`, `remove_page`, `set_missed_sweeps`, `load_page_states`, `record_run`, `recent_runs`, and `begin_run`/`end_run`, which claim the index for one run), and `IndexMismatchError`.
- `schema.py`: `SearchHit` and `PageState`.
- `embedding.py`: the `Embedder` protocol (`model`, `dimension`, `embed_documents`, `embed_query`), used for pages and questions alike, and `check_vectors`.
- `config.py`: the deployment's configuration file, TOML, named by `OWE_CONFIG` (`load_config()` returns a `DeploymentConfig`; `deployments/example.toml` lists every setting at its default; a misspelled setting is an error). `IndexSettings.from_env()` reads it and its `embedder()`, `reader()`, and `writer()` are the only place a store or embedder is chosen. With `OWE_CONFIG` unset, as in `etl.yml` and the live service, `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, and `FIRESTORE_COLLECTION` locate Firestore as before. With a file, `[page_selection]` is in force for every crawl and `[question_log]` for the usage command; the retrieval settings are read and checked, and nothing uses them yet.
- `stores/firestore.py`: `FirestoreSettings`; chunk fields `{url, title, text, last_crawled, url_hash, chunk_index, embedding}`; chunk ID `{md5(url)[:12]}#{chunk_index}` (unchanged from the original pipeline); page-state ID `sha256(url)`; `FirestoreIndexReader.search()` (cosine `find_nearest`) and `FirestoreIndexWriter`. `replace_page` writes new chunks, deletes leftovers, then stores the page hash last.
- `embedders/genai.py`: `GenAIEmbedder` and its default model constants (`gemini-embedding-001`, 768 dimensions), which the configuration file's `[embedding]` can override; refuses vectors of any other size than the one it was given.
- Collections: `osu-knowledge` (chunks), `osu-knowledge-pages` (hashes), `osu-knowledge-runs` (run summaries).
- `stores/postgres.py`: the PostgreSQL store with pgvector, chosen by `[store] kind = "postgres"`; the connection string comes from the environment variable the file names (`OWE_DATABASE_URL`). One schema (`owe`): `indexes` (one `live`, at most one `building`, each with its embedding model and vector size), `passages_<n>` and `pages_<n>` per index, `runs`, `question_log`, `model_calls`, `usage_summaries`. `replace_page` is one transaction; `PostgresIndexWriter(rebuild=True)` writes a second index beside the live one and `switch_to_rebuilt()` swaps them in one transaction; `begin_run` takes an advisory lock; the reader and writer refuse an index built with another embedder. `PostgresUsageLog.delete_older_than(days)` enforces the retention, called by the usage command. Not yet the store of any deployment: Firestore stays `main`'s until the cutover.
- Store tests: `index/tests/test_store_contract.py` runs against both stores; the PostgreSQL half and `test_postgres_store.py` need `OWE_TEST_DATABASE_URL` (a PostgreSQL with pgvector) and are skipped without it. CI starts one and fails if they are skipped.

### Index builder (`index-builder/owe_index_builder/`)

- `scrape/crawler.py`: parallel BFS, per-domain rate limiting, robots.txt, circuit breaker, optional Playwright fallback. Moved verbatim apart from file paths; excluded from ruff. Writes `discovered_urls.json` (with each page's cleaned text) to the working directory.
- `integrate/sources.py`: `load_crawl_output()` (no re-fetching) and `load_seed_pages()`.
- `scrape/sitemaps.py`: reads each host's sitemaps through a fetcher built on the crawler's session and rate limiter; `changed_pages()` chooses the daily run's pages, `coverage()` compares a weekly crawl with the sitemaps. A sitemap never adds a page.
- `integrate/removal.py`: `plan_removals()`, the only place that decides what leaves the index (Q12): at once for 404/410, a redirect, or a page now too short; after `weekly_crawls_before_removal` complete weekly crawls for a page no link reaches or one that keeps failing. `PageState.missed_sweeps` holds the count.
- `usage.py`: the usage summary `owe-index-builder usage` writes and prints. It opens with the refresh status (`summary.refresh_status()`: a `full` or `daily` run ok or partial within 36 hours). The summary is a separate record (`usage_summaries`) from the per-question and per-call log it reads.
- `integrate/text.py`: `clean_and_extract`, `chunk_text` (tiktoken `cl100k_base`, 512 tokens, 64 overlap).
- `integrate/pipeline.py`: `integrate()`: skip pages whose content hash and index fingerprint match the store; otherwise chunk, embed, `replace_page`. Per-page failures are collected, never raised.
- `integrate/summary.py`: `RunSummary`, exit codes, text/markdown/JSON output.
- `cli.py`: `crawl`, `integrate`, `run` (`--mode daily|weekly`, `--scope URL`), `usage`, `freshness`. `_apply_page_selection()` sets the crawler's module settings from the configuration file. With no `OWE_CONFIG` and no `--mode`, as `etl.yml` runs it, nothing here changes behaviour: no rule applies, nothing is removed, no usage is logged. `--mode` without a file is an error.

### Answering engine (`answering-engine/`)

- `owe_answering_engine/workflow.py`: `Answerer.answer(question)` runs the fixed sequence Budget, Retrieve, Score, Reply, Log. The Model is called for the coverage score (0, 1, 2; asked once more if the reply holds no score) and for the reply. The engine, not the Model, writes the Sources block (every URL the search returned, once) and the whole score-0 reply. `BudgetExhausted` at $250 or more over the preceding 24 hours; `AnsweringFailed` otherwise. Every Model call is logged with tokens and cost, failed questions included; an answer that cannot be logged is not given.
- `owe_answering_engine/server.py`: the A2A server (`a2a-sdk` 0.3.26, A2A protocol 0.3.0), `build_app()`, and the `owe-answering-engine` command (`ask "question"` answers once on the terminal). An answer is a completed task with `owe_outcome` and `owe_coverage_score` in its metadata; a budget refusal is JSON-RPC error `-32050` with `data.reason = "budget_exhausted"`; a failure is a failed task. The store and Models open on the first question, so the server starts and serves its card unconfigured.
- `owe_answering_engine/models/`: `ChatModel` (text in, text and token usage out; no tools), `azure_openai.py` (HTTPS to one deployment; endpoint, deployment, and API version from configuration), `genai.py`. `open_model()` reads `[answering]`.
- `owe_answering_engine/pricing.py`: `Prices.from_config()` refuses a file with no input or output price. **Missing pricing never means free.**
- `index/owe_index/usage.py`: `UsageLog`, `UsageReports` (what the Index Builder's usage command and ingestion logging use: `usage_between`, `record_calls`, `write_summary`, `recent_summaries`, `delete_older_than`), `ModelCall`, the purposes (`coverage_score` and `answer` count toward the budget; `question_embedding` and `ingestion` do not), the outcomes. `PostgresUsageLog` keeps it (`question_log`, `model_calls`); `MemoryUsageLog` is the test stand-in. Firestore keeps none, so the engine refuses to answer from it.
- `deployments/development.toml` holds provisional prices for GPT-4.1 mini. Verify them against the Azure deployment before production.
- `tests/test_a2a_contract.py` compares the served card with `tests/fixtures/agent_card.json` and sends an OpenBeavs-shaped `message/send` with a scripted Model. The container's `CMD` is checked against the package's entry point.

### Workflows

- `etl.yml`: timer and manual button only (no push trigger). `INGEST_SOURCE` is `seeds` unless the repo variable `OWE_INGEST_SOURCE=crawl` or the manual input says otherwise.
- `ci.yml`: lock check, ruff, pytest against a PostgreSQL service container, both image builds, and a container start that checks the agent card and validates the reply to one question with `answering-engine/deploy/check_reply.py` (`--expect not-configured`).

## Generated files (gitignored)

`discovered_urls.json`, `graph.html`, `crawl_ctrl.txt`, `ingest_summary.json`. `url_hashes.json` is no longer used; hashes live in the index.
