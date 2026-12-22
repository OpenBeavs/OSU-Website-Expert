# Index builder

The scheduled job. It scrapes oregonstate.edu, then integrates what it found into the index.

- **Steps:** `owe_index_builder/scrape/` crawls from `seeds.txt`, skipping what `exclusions.txt` and each site's `robots.txt` exclude, and writes `discovered_urls.json` with each page's cleaned text. `owe_index_builder/integrate/` reads that file, splits each page into chunks, embeds them, and replaces the page's chunks in the index.
- **Writes:** the index, through `owe-index`. Nothing else.
- **Skips unchanged pages:** each page's content hash is stored in the index, so the skip works on any machine, including a GitHub runner that starts empty.
- **Runs:** GitHub Actions starts it (`.github/workflows/etl.yml`) on a daily timer or by hand. `Dockerfile` packages it for a job runner; nothing uses that image yet.
- **One run at a time:** a run claims the index before it crawls or writes. A run that finds it claimed writes nothing, is recorded as `skipped`, and exits 0. The PostgreSQL store enforces this with an advisory lock; on Firestore every run is granted the claim, and `etl.yml`'s concurrency group keeps runs apart.
- **Environment:** `OWE_CONFIG`, naming the deployment's configuration file ([index/README.md](../index/README.md)), whose `[page_selection]` then replaces `CRAWL_MAX_PAGES`, `CRAWL_MAX_DEPTH`, and `CRAWL_MIN_WORDS` (see "Page selection" below); the index's variables, the crawl limits (`CRAWL_MAX_DEPTH`, `CRAWL_MAX_PAGES`, `CRAWL_DELAY`, and the rest in `.env.example`), and `ETL_MAX_WORKERS`. `OWE_SEEDS_FILE`, `OWE_EXCLUSIONS_FILE`, and `OWE_CRAWL_OUTPUT` override file locations.
- **Tools:** `tools/visualize.py` draws the graph of a crawl from `discovered_urls.json`.

## Commands

| Command | What it does |
|---|---|
| `owe-index-builder crawl` | Scrape. Exits 1 if no page was captured. |
| `owe-index-builder integrate --source crawl` | Integrate every page in the crawl output. |
| `owe-index-builder integrate --source seeds` | Fetch and integrate only the seed URLs. |
| `owe-index-builder run` | Crawl, then integrate what was crawled. Accepts the interactive crawl commands (`stop`, `embed`, `skip ...`). |
| `owe-index-builder run --mode weekly` | The weekly crawl: the whole site from the seed list, then removal of the pages found gone and the sitemap coverage check. Needs `OWE_CONFIG`. |
| `owe-index-builder run --mode daily` | The daily crawl: the indexed pages whose sitemap date changed since the last refresh began, and the new pages they link to. Needs `OWE_CONFIG`, and a refresh on record. |
| `owe-index-builder run --scope URL` | Crawl and integrate one subtree: the address and everything beneath it. `crawl` takes `--scope` too. |
| `owe-index-builder usage` | Write the usage summary to the store and print it; delete questions past their retention. Run every 12 hours. PostgreSQL store only. |
| `owe-index-builder freshness` | Read-only. Exit 1 unless the job ran within `--max-age-hours` (default 36) without failing **and** a refresh succeeded in that time: a `full` one of at least `--min-pages` pages, or a `daily` one. |

`integrate` and `run` take `--dry-run`, `--max-failure-rate`, `--summary-json`, `--workers`, `--skip-thin`, and `--limited`. Exit codes are 0 ok, 1 failed, 2 partial; see the root README.

The host's timer holds three entries and passes the mode: `run --mode daily`, `run --mode weekly`, and `usage` every 12 hours. `etl.yml` passes no mode and sets no `OWE_CONFIG`, and for it every command behaves as it did before the modes existed.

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
- **Runs have a scope.** `full`, `daily`, `limited`, or `seeds`. Only a full or daily run counts as refreshing the index, so a seed-only run can no longer make a stale index look fresh.
- **The crawler records whether it finished.** `discovered_urls.json` carries `completed` and `stopped_by` in its metadata. A crawl an operator stopped (`stop` or `embed`) is integrated as `limited` whichever command integrates it and however many pages it captured. An output without the field is treated the same way.
- **A page is never missing mid-update.** New chunks are written before leftover old ones are deleted.

## Page selection

With a configuration file, every crawl follows the rules in its `[page_selection]` (Design Brief, "Page selection"), and each run record names the settings it ran under. With no file, none of this section applies.

| Rule | Setting | What the code does |
|---|---|---|
| No depth limit | `max_depth` (left out) | Links alone bound the crawl, within `*.oregonstate.edu` and the exclusion list. |
| The page cap is a safety stop | `page_cap` | A crawl that reaches it with pages still queued is recorded as **failed** (exit 1). What it fetched is still refreshed; it counts no page as missed. |
| Short pages | `short_page_words` | A page under this many words has its links followed and is not indexed. An indexed page that becomes short leaves the index. |
| Sitemaps choose the daily pages | `sitemaps_choose_daily_pages` | A daily run reads each indexed host's sitemaps (those `robots.txt` names, else `/sitemap.xml`) and fetches the indexed pages whose `<lastmod>` is at or after the start of the last successful refresh, then follows only links to pages the index does not hold. A page with no sitemap entry, or no date, is refreshed weekly. A day with no changed page requests nothing and is ok. |
| Sitemaps check coverage | `sitemaps_check_coverage` | After a complete weekly crawl, the run record's `sitemaps` counts the pages listed and reached, listed but reached by no link, and reached but not listed, with up to 20 examples of each. |
| A sitemap never adds a page | none | Only a chain of links from the seed list does. |
| Removal | `weekly_crawls_before_removal` | See below. |

**What leaves the index (Q12).** Whatever the crawl, a page it fetched and found gone leaves at once: it answered 404 or 410; it redirected (the page is indexed at the address it redirected to, if that is on the site, and the old address is removed); or it is now too short. A weekly crawl that covered the whole site also counts each indexed page it did not reach, or could not fetch for another reason, and removes it when the count reaches the setting (2). A crawl that reaches the page again sets its count back to zero.

Nothing is removed on a guess. A crawl that was cut short, hit the page cap, or was kept to a `--scope` counts no page as missed, nor does it count pages on a domain it gave up on. And when more than `--max-failure-rate` of the pages a crawl tried failed with an error other than 404 or 410, the run removes nothing at all, because a firewall block looks like that. The run record says so in `removal_withheld`.

**Crawl scope by URL prefix.** `--scope https://advantage.oregonstate.edu/ip-licensing` starts the crawl at that address and keeps it there and beneath it (`/ip-licensing/forms`, not `/ip-licensing-archive`). A scoped run is `limited`, never a refresh; it removes the pages it finds gone and counts none as missed.

## The usage summary

`owe-index-builder usage` reads the usage log (each question, each Model call) from the end of the previous summary to now, writes one **usage summary** to the store, and prints the same text. The summary is a record of its own (`usage_summaries` in PostgreSQL, `record_type: usage_summary`), kept apart from the per-question and per-call records it is computed from (`question_log`, `model_calls`), which it does not change.

It opens with whether a refresh (a `full` or `daily` run that ended ok or partial) has succeeded in the last 36 hours, because the administrators learn of a stopped refresh here. Every run record under a configuration file opens with the same line. Then: questions by outcome; the answering cost in the period and over the preceding 24 hours against the budget; each period the budget stopped answering; Model calls by purpose with tokens and cost; the Index Builder runs that finished; and how many questions past `[question_log] retention_days` it deleted (their Model calls are kept).

A run's embedding calls are written to the usage log under the purpose `ingestion`, outside the answering budget, with tokens estimated at four characters each. With no `[embedding] usd_per_million` the cost is recorded as unknown, never zero. Firestore keeps no usage log, so there a run logs nothing and `usage` exits 1.

## Not built: document ingestion (Q15)

Linked PDFs, Word files, spreadsheets, and slide decks are still skipped (`SKIP_EXTENSIONS` in the crawler). It waits on the retrieval details the Design Brief leaves open:

- how tables and spreadsheet rows become passages;
- whether scanned PDFs get text recognition;
- whether ingestion flags likely prompt injection (Q17);
- which converter to use, which follows from the three above, and a size limit for one document.

## Provisional choices

These are in the code and are not in the Design Brief. Each is a setting or a small change if John decides otherwise.

- **A page-cap run still refreshes what it fetched.** The brief says only that the run is recorded as failed.
- **A daily run compares sitemap dates with the start of the last successful refresh**, and a date with no time counts for its whole day, so some pages are fetched twice and none is missed.
- **A daily run with nothing changed is ok**, not failed.
- **A page that became too short leaves at once**, like a dead one.
- **A redirect off the site removes the old address and indexes nothing.**
- **An indexed page that `robots.txt` now disallows, or the exclusion list now excludes, is counted as missed** and leaves after two weekly crawls.
- **Removal is withheld when the crawl lost more than the failure rate to errors other than 404 or 410.**
- **`--mode` and `--scope` cannot be combined**, and a scoped run counts no page as missed, since a link from outside the scope may still reach it.
- **With a configuration file and no `--mode`**, `run` crawls the whole site under the rules and removes only what it fetched and found gone.
