# OSU Website Expert (OWE)

The OWE is an OpenBeavs expert agent. It answers questions about Oregon State University from the public pages of oregonstate.edu. The OpenBeavs Chat System reaches it over A2A after the Agent Registry names it.

The OWE has two parts that run separately and one index between them. The **index builder** runs on a schedule: it scrapes the site and integrates the pages into the index. The **answering engine** runs whenever the Chat System calls: it searches the index, scores how well the passages cover the question, answers with its sources, and logs what the answer cost.

```
index/                 the OWE's knowledge index: the contract both parts share
index-builder/         scheduled job: scrape oregonstate.edu, then integrate pages into the index
answering-engine/      A2A server: answers questions from the index
tests/end-to-end/      build an index from fixture pages, then answer from it
docs/                  operations (rollout, rollback, IAM, monitoring)
.github/workflows/     etl.yml (the schedule) and ci.yml (tests, lint, image builds)
```

OpenBeavs Department Knowledge (ODK), a different expert, was removed from this repository on 2026-12-14. Its last version is at the tag `odk-final`.

## Rules the tree follows

1. **The embedding model, vector size, document fields, and store calls are defined once, in `index/`.** Both parts import them. A question embedded with a different model than the pages were matches the wrong passages with no error.
2. **Each part is its own package** with its own `pyproject.toml` and `Dockerfile`. Neither imports the other, and the answering engine's image carries none of the scraper's dependencies.
3. **Only the index builder writes the index.** The answering engine uses a reader that can only search, and writes only the usage log.
4. **The answering engine serves A2A from one entry point**, locally and deployed, with one agent card.

> **The answering engine in this repository needs the PostgreSQL store.** Its budget is enforced from the usage log, which only PostgreSQL keeps; on Firestore it refuses to answer. It therefore cannot replace the live Cloud Run service as that service is configured (Firestore, no `OWE_CONFIG`), and `answering-engine/deploy/deploy.py` stops if asked to. The earlier ADK revision keeps running there until the cutover to Azure. Firestore gets no usage log: the design retires it.
5. **Build each image from the repository root**, because both copy `index/` and the lock file: `docker build -f answering-engine/Dockerfile .`

## Set up

Requires [uv](https://docs.astral.sh/uv/) and Python 3.11 or 3.12.

```bash
uv sync --all-packages        # installs the exact versions in uv.lock
uv run pytest                 # offline, no credentials
uv run ruff check . && uv run ruff format --check .
```

To run against real services, copy `.env.example` to `.env`, fill it in, and pass it with `--env-file`. Nothing reads `.env` on its own.

## Run

```bash
# Answering engine: the container's command, with a configuration file (answering-engine/README.md)
OWE_CONFIG=deployments/development.toml uv run --env-file .env owe-answering-engine --port 8080
#   card: http://127.0.0.1:8080/a2a/osu_website_expert/.well-known/agent-card.json
#   RPC:  http://127.0.0.1:8080/a2a/osu_website_expert

# Index builder
uv run owe-index-builder integrate --source crawl --dry-run     # safe: see below
uv run --env-file .env owe-index-builder crawl                  # crawls the live site
uv run --env-file .env owe-index-builder integrate --source crawl
uv run --env-file .env owe-index-builder run                    # crawl, then integrate
uv run --env-file .env owe-index-builder freshness              # exit 1 unless a FULL refresh succeeded recently
```

`--dry-run` embeds nothing, writes nothing, records no hashes, opens no connection to the store, and needs no credentials. With `--source seeds` it does not fetch the seed pages either. It does **not** make `crawl` or `run` safe: those always request pages from oregonstate.edu.

### Index builder exit codes

| Code | Meaning |
|---|---|
| 0 | Every page was crawled and indexed (or was unchanged), and the run was recorded. |
| 1 | Failed: bad configuration, no usable input, nothing succeeded, or more than `--max-failure-rate` (default 10%) of the pages attempted failed. |
| 2 | Partial: something went wrong, within the limit. The rest were indexed. What went wrong is listed in the summary; failed pages are retried on the next run. |

A page counts as failed whether the **crawl** could not fetch it or **integration** could not chunk, embed, or store it, and the rate is taken over every page attempted. A crawl that lost most of the site therefore fails the run, even if the few pages it did capture were indexed perfectly. A domain the crawler gave up on, or a run that could not be recorded, makes the run partial at best. The printed status and the exit code come from the same calculation and cannot disagree.

Each run prints a summary, writes it to `--summary-json` if asked, adds it to the GitHub run page, and records it in the index (`osu-knowledge-runs`) with its **scope**:

| Scope | Meaning |
|---|---|
| `full` | The crawler's output from a crawl at full limits (5,000 pages, depth 3, or more). Under a configuration file: a crawl of the whole site that ran to its own end without reaching the page cap. |
| `daily` | A `run --mode daily`: the indexed pages whose sitemap date changed, and the new pages they link to. |
| `limited` | A reduced crawl: a trial at lower limits, a crawl that was interrupted (the crawler records this in its output), a crawl kept to a `--scope`, one that hit the page cap, or `--limited`. |
| `seeds` | The seed list only. |

### Freshness

`owe-index-builder freshness` answers two different questions and exits 1 unless both are yes:

- **Is the job alive?** A run finished within `--max-age-hours` (default 36) and did not fail.
- **Is the knowledge fresh?** A `full` run succeeded within that time and covered at least `--min-pages` pages (default 100), or a `daily` run succeeded within it.

A seed-only or limited run keeps the job alive but never makes the knowledge fresh. That is the case the old setup hid for months: a green daily job that refreshed one page.

## Dependencies

All three packages resolve from one lock file, `uv.lock`. The workspace is pinned to the library versions the live answering service was built with on 2026-04-24 (`exclude-newer` in `pyproject.toml`; `a2a-sdk` 0.3.26, which serves A2A protocol 0.3.0). To upgrade, move that date forward, run `uv lock --upgrade`, and run the tests: `answering-engine/tests/test_a2a_contract.py` fails if the agent card or the request format changes.

## Where things run

See [docs/operations.md](docs/operations.md) for the live resources, the release and rollback checklist, and the IAM, secret, and monitoring changes that are proposed but not applied.
