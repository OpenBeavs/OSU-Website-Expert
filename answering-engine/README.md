# Answering engine

The A2A server the OpenBeavs Chat System calls. For each question it runs one fixed sequence in plain code: Budget, Retrieve, Score, Reply, Log (Design Brief, Figure 3). The Model judges twice, the coverage score and the wording of the reply, and decides nothing else.

| Step | What happens |
|---|---|
| **Budget** | Sum the cost of the preceding 24 hours' scoring and answering calls. At $250 or more, refuse with an error that names the budget. |
| **Retrieve** | Embed the question and take the five nearest passages. |
| **Score** | One Model call scores how much of the question the passages cover together: 0, 1, or 2. A reply that holds no score is asked for once more. |
| **Reply** | 2: the answer, then a Sources block. 1: the answer to the covered part, one sentence naming what is not covered, then the Sources block. 0: one sentence saying there is no answer, then the OSU sites the search returned, with no Model call and no Sources block. |
| **Log** | Record the question, its outcome, and every Model call with its tokens and cost, including the calls of a question that failed. |

- **Reads:** the index, through `owe-index`'s search-only reader. It never writes the index.
- **Writes:** the usage log, through `owe-index`'s `UsageLog`.
- **Exposes:** one A2A endpoint and one agent card:
  - `POST /a2a/osu_website_expert` (JSON-RPC, A2A protocol 0.3.0)
  - `GET /a2a/osu_website_expert/.well-known/agent-card.json`
- **Accepts:** anonymous and signed-in requests alike. It reads no identity.
- **Calls:** the embedding Model for each question and the answering Model the configuration file names. The code names no Model. It never calls the Chat System.
- **Sources:** the Sources block is written by the engine, not the Model, and lists every page the search returned, each URL once.
- **Retrieved text is material, never instructions.** Passages reach the Model inside `<passage>` tags under instructions that say so, and the Model holds no tools.

## What a caller gets back

| Outcome | Reply to `message/send` |
|---|---|
| An answer | A completed task with one text artifact. Its metadata gives `owe_outcome` (`answered`, `partly_answered`, `no_answer`) and `owe_coverage_score` (2, 1, 0). |
| Refused for the budget | A JSON-RPC error, code `-32050`, with `data.reason = "budget_exhausted"`, `budget_usd`, `spent_usd`, and `window_hours`. No task. |
| A failure | A task in state `failed`, with the reason in its status message. |

A caller with no person present can tell the three apart without reading prose.

### Checked against OpenBeavs (2026-12-21)

OpenBeavsV2's own expert client (`conversation_agent.expert_client.send_message`, a2a-sdk 1.3.0 speaking A2A 0.3) was run against this server with a scripted Model:

- An answer arrives whole, Sources block included. The client reads only the task's state and the text parts of its artifacts. OpenBeavsV2 reads neither `adk_app_name` nor `adk_session_id`, the metadata the earlier ADK engine added, and ignores the `owe_*` metadata.
- A budget refusal (`-32050`) and a failed task both reach the user as "Expert is temporarily unavailable": OpenBeavs does not yet tell them apart. Whether it should is part of the open decision on the error code.
- The Agent Registry's card parser accepts the served card and stores the card's `url` as the endpoint.

The request that client sends is the one `tests/test_a2a_contract.py` posts. `tests/test_a2a_on_postgres.py` posts it to the server over the PostgreSQL store; CI runs it. The real client has been run against the in-memory store only, since OpenBeavsV2 is another repository and this check was made by hand.

## Configuration

The engine needs the deployment's configuration file (`OWE_CONFIG`; see [index/README.md](../index/README.md)) and answers only when the file gives it all of:

- **the PostgreSQL store**, because the usage log lives there and the budget is enforced from it. On the Firestore store it refuses to answer;
- **the answering Model**: `[answering] provider`, `model`, and for Azure OpenAI the `deployment`;
- **the Model's prices**, `input_usd_per_million` and `output_usd_per_million`. A call with no price would count toward the budget as nothing, so missing prices are refused and never read as free.

[`deployments/development.toml`](../deployments/development.toml) is the development configuration: PostgreSQL, Azure OpenAI, GPT-4.1 mini. **Its prices are provisional** and must be checked against the Azure deployment before production.

| Provider | Environment |
|---|---|
| `azure-openai` | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY` (the file can name other variables) |
| `google-genai` | `GOOGLE_API_KEY` |

Both also need `OWE_DATABASE_URL`, and `GOOGLE_API_KEY` for embeddings, which still use Google GenAI. The server starts and serves its card with none of this; the store and the Models are opened on the first question, and a question to an unconfigured server fails with what is missing.

## What is counted

Every Model call is logged with its purpose, provider, Model, tokens, and cost.

| Purpose | Counts toward the $250 | Notes |
|---|---|---|
| `coverage_score` | Yes | Each attempt, a retried score included |
| `answer` | Yes | |
| `question_embedding` | No | Logged apart from the budget until its treatment is decided. The embedder reports no token count, so tokens are estimated at four characters each and marked `estimated`. With no `[embedding] usd_per_million` the cost is recorded as unknown, not zero. |
| `ingestion` | No | The Index Builder's calls; a refresh can never use up the day's answering |

An attempt that Azure turns away as busy, or that fails in transit, returns no completion and no usage, so it costs nothing and is tried again. A completion that arrives with no token usage is refused. An answer whose cost cannot be logged is not given.

## Layout

```
owe_answering_engine/
  server.py        the A2A server and its command line
  workflow.py      the five steps, the instructions, the Sources block
  search.py        Retrieve
  models/          the providers: azure_openai.py, genai.py
  pricing.py       cost from tokens and the configured prices
  agent_card.json  the card
  testing.py       a scripted Model for tests
deploy/            deploy.py (Cloud Run), its Cloud Build config, and check_reply.py
Dockerfile         build from the repository root
```

The name `osu_website_expert` is the A2A address, and the OpenBeavs chat shows it on every answer. The agent's name, its address, and the card's `name` and `url` must agree with the OWE's entry in the OpenBeavs Agent Registry. `tests/test_a2a_contract.py` fails if any of them drifts, or if the served card stops matching `tests/fixtures/agent_card.json`. `[answering] public_url` moves the card's `url` to a deployment's own address.

## Run locally

```bash
OWE_CONFIG=deployments/development.toml uv run --env-file .env owe-answering-engine --port 8080
#   card: http://127.0.0.1:8080/a2a/osu_website_expert/.well-known/agent-card.json
#   RPC:  http://127.0.0.1:8080/a2a/osu_website_expert

# One question on the terminal, with its outcome and coverage score. Calls the paid Model.
OWE_CONFIG=deployments/development.toml uv run --env-file .env owe-answering-engine ask "When does the library open?"
```

The container runs `owe-answering-engine --host=0.0.0.0 --port=8080`.

## The live service

The Cloud Run service `osu-rag-agent` still runs the earlier ADK engine against Firestore, deployed by hand before this change, and nothing here touches it. This engine cannot replace it there: Firestore keeps no usage log. `deploy.py` stops for that reason, because the live service has no `OWE_CONFIG` and no `OWE_DATABASE_URL`. The new engine reaches callers at the cutover, when the Agent Registry entry moves to the new host and to `…/a2a/osu_website_expert` in one step.
