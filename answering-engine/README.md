# Answering engine

The A2A server the OpenBeavs Chat System calls. It searches the index for the passages closest to the question and answers from them, ending with the most relevant source URL.

- **Reads:** the index, through `owe-index`'s search-only reader. It never writes.
- **Exposes:** one A2A endpoint and one agent card, from one entry point used both locally and deployed:
  - `POST /a2a/osu_website_expert` (JSON-RPC, A2A protocol 0.3.0)
  - `GET /a2a/osu_website_expert/.well-known/agent-card.json`
- **Accepts:** anonymous and signed-in requests alike, because the OWE serves public pages.
- **Calls:** the embedding model for each question, and its LLM: the configuration file's `[answering] model`, or `gemini-2.5-flash` when none is named. It never calls the Chat System.
- **Environment:** `GCP_PROJECT_ID`, `GOOGLE_API_KEY`, `FIRESTORE_COLLECTION`, or `OWE_CONFIG` naming the deployment's configuration file ([index/README.md](../index/README.md)). The index's settings are read on the first question, so the server starts and serves its card without them; the file's `[answering]` section is read at start.

## Layout

```
owe_answering_engine/     the agent and its search tool
agents/osu_website_expert/  what `adk api_server --a2a` serves: agent.json (the card) and a
                          three-line agent.py that imports the agent
deploy/                   deploy.py, its Cloud Build config, and check_reply.py (validates a reply)
Dockerfile                build from the repository root
```

The folder name `osu_website_expert` is the A2A address, and the OpenBeavs chat shows it on every answer. The folder, the agent's `name`, and the card's `name` and `url` must agree with the OWE's entry in the OpenBeavs Agent Registry, so a deployment that changes any of them updates that entry in the same step. `tests/test_a2a_contract.py` fails if any of them drifts, or if the served card stops matching `tests/fixtures/agent_card.json`.

Until the first deployment after 2026-12-15, Cloud Run still serves the old name, `osu_rag_agent`, at `…/a2a/osu_rag_agent`, and the Registry still points there. Deploying this code moves the address to `…/a2a/osu_website_expert`; update the Registry entry in the same step, or the OpenBeavs chat loses the OWE.

## Run locally

```bash
uv run --env-file .env adk api_server --a2a --no_use_local_storage --port 8080 answering-engine/agents
```

This is the container's command. The earlier `run_a2a.py` served a different card at a different address and was removed.

`--no_use_local_storage` keeps sessions in memory. Without it, ADK creates a session database under `agents/osu_website_expert/.adk/` on the first question. The image runs as a user who cannot write there, so the card would be served while every question failed. (On Cloud Run, ADK switches to in-memory sessions by itself; the flag makes every other host behave the same.) OpenBeavs starts a fresh conversation on each request, so in-memory sessions lose nothing.

## Deploy

```bash
python answering-engine/deploy/deploy.py              # shows the plan; changes nothing
python answering-engine/deploy/deploy.py --execute    # builds, deploys at 0% traffic
```

The script never sets or replaces environment variables, never changes IAM, and never moves traffic. It stops if the live service lacks a required setting. It prints the commands to check, promote, and roll back the new revision. See [docs/operations.md](../docs/operations.md) for the full checklist.
