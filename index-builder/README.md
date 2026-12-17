# Index builder

The scheduled job. It scrapes oregonstate.edu, then integrates what it found into the index.

- **Steps:** `owe_index_builder/scrape/` crawls from `seeds.txt`, skipping what `exclusions.txt` and each site's `robots.txt` exclude, and writes `discovered_urls.json` with each page's cleaned text. `owe_index_builder/integrate/` reads that file, splits each page into chunks, embeds them, and replaces the page's chunks in the index.
- **Writes:** the index, through `owe-index`. Nothing else.
- **Skips unchanged pages:** each page's content hash is stored in the index, so the skip works on any machine, including a GitHub runner that starts empty.
- **Runs:** GitHub Actions starts it (`.github/workflows/etl.yml`) on a daily timer or by hand. `Dockerfile` packages it for a job runner; nothing uses that image yet.
- **One run at a time:** a run claims the index before it crawls or writes. A run that finds it claimed writes nothing, is recorded as `skipped`, and exits 0. The PostgreSQL store enforces this with an advisory lock; on Firestore every run is granted the claim, and `etl.yml`'s concurrency group keeps runs apart.
- **Environment:** `OWE_CONFIG`, naming the deployment's configuration file ([index/README.md](../index/README.md)), whose `page_cap` then replaces `CRAWL_MAX_PAGES`; the index's variables, the crawl limits (`CRAWL_MAX_DEPTH`, `CRAWL_MAX_PAGES`, `CRAWL_DELAY`, and the rest in `.env.example`), and `ETL_MAX_WORKERS`. `OWE_SEEDS_FILE`, `OWE_EXCLUSIONS_FILE`, and `OWE_CRAWL_OUTPUT` override file locations.
- **Tools:** `tools/visualize.py` draws the graph of a crawl from `discovered_urls.json`.

## Commands

| Command | What it does |
|---|---|
| `owe-index-builder crawl` | Scrape. Exits 1 if no page was captured. |
| `owe-index-builder integrate --source crawl` | Integrate every page in the crawl output. |
| `owe-index-builder integrate --source seeds` | Fetch and integrate only the seed URLs. |
| `owe-index-builder run` | Crawl, then integrate what was crawled. Accepts the interactive crawl commands (`stop`, `embed`, `skip ...`). |
| `owe-index-builder freshness` | Read-only. Exit 1 unless the job ran within `--max-age-hours` (default 36) without failing **and** a `full` refresh of at least `--min-pages` pages succeeded in that time. |

`integrate` and `run` take `--dry-run`, `--max-failure-rate`, `--summary-json`, `--workers`, `--skip-thin`, and `--limited`. Exit codes are 0 ok, 1 failed, 2 partial; see the root README.

`integrate` validates the configuration file named by `OWE_CONFIG` before loading
pages or fetching seed URLs, including during a dry run. A missing or invalid
configuration file exits 1 and reports the error in the run summary. Dry runs
need no credentials and open no store or embedding client; they validate the
file, not access to the configured services.

## What changed from `etl_pipeline.py`

- **CI now integrates what it crawled.** The old workflow ran the pipeline without its `--crawl` flag, so it read the one-line seed file and ignored the crawl output. Every scheduled run since 2026-03-06 refreshed only the home page.
- **Hashes moved from `url_hashes.json` into the index.** The file lived on the runner's disk and started empty on every run.
- **A dry run changes nothing.** The old one saved hashes for pages it had not indexed, so a later real run on the same machine skipped them.
- **Failures fail the run.** The old pipeline exited 0 even when every page failed. Runs with no input, no successes, or too many failures now exit 1.
- **Crawl failures count.** Pages the crawler could not fetch are added to the failure rate, and a domain it gave up on is reported, so a crawl that lost most of the site cannot be followed by a green integration step.
- **Runs have a scope.** `full`, `limited`, or `seeds`. Only a full run counts as refreshing the index, so a daily seed-only run can no longer make a stale index look fresh.
- **The crawler records whether it finished.** `discovered_urls.json` carries `completed` and `stopped_by` in its metadata. A crawl an operator stopped (`stop` or `embed`) is integrated as `limited` whichever command integrates it and however many pages it captured. An output without the field is treated the same way.
- **A page is never missing mid-update.** New chunks are written before leftover old ones are deleted.

## Known limit

Pages that disappear from the site are not removed from the index. Removing them needs a rule for telling "gone" from "not reached by this crawl", and deleting is not reversible, so it was left for a separate decision.
