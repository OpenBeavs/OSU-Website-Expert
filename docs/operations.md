# Operations: where the OWE runs, how to release it, how to roll back

Nothing in this document has been applied. The restructure changed code only. Every command here that changes a live resource is for a person to run after review.

Facts below were read from Google Cloud and GitHub on 2026-11-30 with read-only commands.

## What runs where

The live answering service described here is the earlier ADK engine on Firestore. The engine now in this repository runs its own A2A server and needs the PostgreSQL store, so it cannot be deployed over this service, and `deploy.py` stops if asked to. Step 4 of the release checklist below applies to the ADK engine as of #7 and earlier; the new engine's deployment is written with the Azure work.

All Google Cloud resources are in one project: `osu-genesis-hub` (number `716080272371`, display name "OpenBeavs").

| Thing | What it is | Value |
|---|---|---|
| Hosting | Runs the answering engine's container | Cloud Run service `osu-rag-agent`, `us-west1`, public. [Console](https://console.cloud.google.com/run/detail/us-west1/osu-rag-agent/revisions?project=osu-genesis-hub) |
| Endpoint | What OpenBeavs calls | `https://osu-rag-agent-716080272371.us-west1.run.app/a2a/osu_rag_agent`. The next deployment moves it to `…/a2a/osu_website_expert`; update the Agent Registry entry in the same step (`answering-engine/README.md`) |
| Database | The Firestore instance | `(default)`, Native mode, `nam5`. [Console](https://console.cloud.google.com/firestore/databases?project=osu-genesis-hub) |
| Collection | The OWE's chunks | `osu-knowledge` (37,625 documents). [Console](https://console.cloud.google.com/firestore/databases/-default-/data/panel/osu-knowledge?project=osu-genesis-hub) |
| Vector index | Makes similarity search possible | field `embedding`, 768 dimensions, flat. [Console](https://console.cloud.google.com/firestore/databases/-default-/indexes?project=osu-genesis-hub) |
| Scheduler | Starts the index builder | GitHub Actions, [`etl.yml`](https://github.com/OpenBeavs/OSU-Website-Expert/actions/workflows/etl.yml). Not Cloud Scheduler. |
| Writer identity | What the index builder writes as | `osu-rag-etl@osu-genesis-hub.iam.gserviceaccount.com`, `roles/datastore.user`, through the repo secret `GCP_SA_KEY`. [Console](https://console.cloud.google.com/iam-admin/serviceaccounts?project=osu-genesis-hub) |
| Runtime identity | What the answering engine runs as | the default compute service account, which holds `roles/editor` |
| Embedding key | Used by both parts | API key "OSU RAG Database Embeddings" (created 2026-02-17, restricted to the Gemini API) is the likely one. [Console](https://console.cloud.google.com/apis/credentials?project=osu-genesis-hub). The match was not confirmed, because confirming it means reading the key. |

Other collections in the same database belong to other work: `odk-knowledge`, `advantage-knowledge`, `ta-test-knowledge`.

### State of the index on 2026-11-30

- 37,563 of the 37,625 chunks were last written between 2026-02-25 and 2026-03-06. 60 more date from March to May. Two were written since: the home page, daily.
- The schedule is active (re-enabled 2026-11-18) and green every day, but until this restructure it re-embedded only the seed URL. The index is about nine months old.
- The deployed answering engine (revision `osu-rag-agent-00012-b4j`, built 2026-04-24) was built from source identical to `main` at `e37c9a5`.

## Release checklist

Each step is separate. Stop after any step; nothing later depends on going further.

### 1. Merge the pull request

Effect on production:

- **The answering engine: none.** It is deployed by hand, not from git.
- **Pushes to `main` no longer start a crawl.**
- **The next scheduled run (06:00 UTC, usually hours later) runs the new code** in `seeds` mode, which integrates the same single seed URL the old workflow did. It also creates two small collections the first time: `osu-knowledge-pages` (one document) and `osu-knowledge-runs` (one document per run). No existing document changes shape.

Before merging, exercise the new workflow from the branch with nothing written:

1. Push the branch. GitHub runs `ci.yml` on the pull request: tests, lint, both image builds, and a container start that compares the served agent card with production's. **The image builds have not been run anywhere yet**; this is their first verification.
2. Actions → "OWE Index Builder" → Run workflow → branch `restructure/owe-packages`, `ingest_source: crawl`, `dry_run: true`, `crawl_max_pages: 50`. It crawls 50 pages (as the daily job already does, at larger scale) and reports what it would index. It embeds and writes nothing.

Roll back: revert the merge commit. The two new collections can stay; nothing reads them but the index builder.

### 2. Confirm the first scheduled run

Open the run. Its summary page shows a table: status, source `seeds (scope: seeds)`, pages offered 1, updated 1 (or unchanged 1 from the second day on). Then:

```bash
uv run --env-file .env owe-index-builder freshness
# JOB OK: last run finished ...h ago, status ok, scope seeds ...
# KNOWLEDGE STALE: none of the last N run(s) was a successful full refresh ...
# (exit 1)
```

Exit 1 is the correct answer at this point: the job is alive, and the index is still nine months old. It turns to `KNOWLEDGE FRESH` only after step 3.

### 3. Turn on real ingestion (a production decision)

This is the step that makes the index current again. It rewrites the index's content, so decide it on its own.

What the first full run does: with no stored hashes yet, it embeds every crawled page once (up to `crawl_max_pages`, 5,000 by default) and overwrites those pages' chunks. Order of cost: tens of millions of embedding tokens, a few US dollars at list price; check current Gemini pricing and the key's rate limits first, because rate-limited pages are reported as failures. Later runs embed only pages whose text changed.

1. Take a backup first. Firestore has no point-in-time recovery or delete protection enabled (see "Proposed changes").
   ```bash
   gcloud firestore export gs://<a-bucket-in-nam5>/owe-backup-$(date +%F) \
     --collection-ids=osu-knowledge --project=osu-genesis-hub
   ```
2. Trial: Run workflow with `ingest_source: crawl`, `crawl_max_pages: 50`, `dry_run: false`. Check the summary, then ask the live agent about one of those pages. The run is recorded with scope `limited`, so it does not count as a refresh.
3. Full run: Run workflow with `ingest_source: crawl` and default limits. Look at "Failed in crawl" and "Failure rate" in its summary first on a dry run: the run fails when more than 10% of the pages attempted fail, crawl failures included. The site's normal rate of unreachable pages has not been measured, so the limit (`--max-failure-rate`) may need setting from what that dry run shows. `owe-index-builder freshness` should then print `KNOWLEDGE FRESH`.
4. Make it the schedule's behaviour: repository Settings → Secrets and variables → Actions → Variables → `OWE_INGEST_SOURCE` = `crawl`.

Roll back: delete the `OWE_INGEST_SOURCE` variable; the schedule returns to `seeds`. Chunks already rewritten hold newer text from the same pages, embedded with the same model, so the answering engine is unaffected by a rollback. To restore the old content exactly, import the backup from step 1.

Not handled: pages that no longer exist on the site stay in the index. Most of the 37,563 old chunks will remain until a pruning rule is decided.

### 4. Deploy the restructured answering engine

Needed only to run the restructured code in production. The live revision keeps working without it, because the index's chunk format did not change.

```bash
python answering-engine/deploy/deploy.py --project osu-genesis-hub            # plan only
python answering-engine/deploy/deploy.py --project osu-genesis-hub --execute  # build + deploy at 0% traffic
```

Then, with the commands the script prints:

1. Fetch the candidate's card at its tagged URL. It must equal `answering-engine/tests/fixtures/agent_card.json`.
2. Send one question to the candidate's tagged URL (one Gemini call and one Firestore read), save the response, and check it: `python answering-engine/deploy/check_reply.py reply.json --request-id <the id you sent> --expect answer`.
3. Promote: `gcloud run services update-traffic osu-rag-agent --to-tags=candidate-<sha>=100 ...` If the candidate's card names a different address from the one serving now, as the first deployment after the `osu_website_expert` rename does, update the OWE's Agent Registry entry to the new address at the same moment.
4. Ask a question through OpenBeavs.

Roll back, one command, takes effect in seconds:

```bash
gcloud run services update-traffic osu-rag-agent --region=us-west1 --project=osu-genesis-hub \
  --to-revisions=osu-rag-agent-00012-b4j=100
```

The endpoint URL, the agent name, the card, the collection, and the embedding model are all unchanged, so the Agent Registry entry needs no change at any step.

After the first tagged deploy, traffic is pinned to a named revision and no longer follows "latest". Every later deploy needs an explicit promote, which is the intent.

## Proposed changes (not applied)

Each is independent. Commands are starting points to review against current `gcloud` documentation.

### Give the answering engine a read-only identity

Today it runs as the default compute service account with `roles/editor`, so a prompt-injected or buggy engine could write or delete the index. The code now uses a search-only reader; IAM should enforce the same.

```bash
gcloud iam service-accounts create owe-answering-engine --project=osu-genesis-hub \
  --display-name="OWE answering engine (read-only)"
gcloud projects add-iam-policy-binding osu-genesis-hub \
  --member=serviceAccount:owe-answering-engine@osu-genesis-hub.iam.gserviceaccount.com \
  --role=roles/datastore.viewer
# then deploy a revision that runs as it, at 0% traffic, and promote after checking:
gcloud run deploy osu-rag-agent --region=us-west1 --project=osu-genesis-hub \
  --image=<current image> --no-traffic --tag=readonly-sa \
  --service-account=owe-answering-engine@osu-genesis-hub.iam.gserviceaccount.com
```

`roles/datastore.viewer` is project-wide read. Scoping it to one collection needs IAM Conditions or a separate database; neither is proposed here.

### Move the embedding key into Secret Manager

`GOOGLE_API_KEY` is a plain environment variable on the service, readable by anyone who can view the service. Store it as a secret, grant the runtime identity `roles/secretmanager.secretAccessor` on that one secret, then deploy a revision at 0% traffic with `--remove-env-vars=GOOGLE_API_KEY --update-secrets=GOOGLE_API_KEY=<secret>:latest`, check it, and promote. `deploy.py` checks only that a setting named `GOOGLE_API_KEY` exists, so it works with either form.

### Replace the long-lived GitHub key

The repo secret `GCP_SA_KEY` is a service-account key created 2026-02-25 that never expires. Workload Identity Federation lets the workflow sign in as `osu-rag-etl` with no stored key: create a workload identity pool and GitHub provider restricted to `OpenBeavs/OSU-Website-Expert`, grant it `roles/iam.workloadIdentityUser` on the service account, add `id-token: write` to the embed job's permissions, switch the auth step to `workload_identity_provider` + `service_account`, then delete the key and the secret.

### Protect the database

```bash
gcloud firestore databases update --database='(default)' --project=osu-genesis-hub \
  --delete-protection --enable-pitr
```

The database is shared with other collections, so agree this with their owners.

### Alarm on staleness

The failure that went unnoticed was silence: a green schedule that refreshed nothing. Two checks cover it.

- **Run records.** Every real run writes its outcome and its scope to `osu-knowledge-runs`. `owe-index-builder freshness --max-age-hours 36` checks two things separately: that the job ran in time without failing, and that a *full* refresh succeeded in time. Seed-only runs and limited trials satisfy the first and never the second. To alarm on it, add a small scheduled workflow that runs that command with the same secrets as the embed job; GitHub emails the person who last enabled the schedule when it fails. Add it only after step 3, or it will (correctly) fail every day.
- **The schedule itself.** GitHub disables scheduled workflows in a public repository after 60 days without repository activity. It was last re-enabled on 2026-11-18. Any push, including merging this work, restarts the count. Check with:
  `curl -s https://api.github.com/repos/OpenBeavs/OSU-Website-Expert/actions/workflows | grep '"state"'`

### Cold starts

The first request after idle took 20–33 seconds in the two weeks before 2026-11-30; warm requests take about 3. OpenBeavs' conversation agent gives an expert 30 seconds by default (`CHRIS_EXPERT_TIMEOUT_SECONDS`), so a cold first question can time out. Options: `--min-instances=1` on the service (a standing cost), or a longer timeout on the OpenBeavs side. The restructured image installs fewer packages, which may help; that has not been measured.

## What could not be verified

- **The container images have never been built.** No Docker on the machine the restructure was done on. The Dockerfiles' install step was rehearsed outside Docker. The container's command was run through the ADK command line on Linux as a non-root user against agent folders that could not be written, and questions were answered. `ci.yml` builds both images, starts the answering engine, and sends it a question; the step fails on a transport error, and `check_reply.py` requires a well-formed JSON-RPC reply that stopped for exactly one reason, the container's missing API key.
- **Cloud Build and `gcloud run deploy --image`** (`deploy.py --execute`) were not run. Plan mode was run against the live service and read it correctly.
- **The real Firestore and embedding services** were not used by any test. The store classes are tested against an in-memory client that implements only the calls they make.
- **The installed library versions inside the live image** are inferred from the build date, and confirmed only by the agent card's protocol version (0.3.0).
- **GitHub branch protection, repository secrets' names, and workflow logs** could not be read (no `gh` CLI, and those endpoints need authentication). `main` reports `protected: false` on the public API.
