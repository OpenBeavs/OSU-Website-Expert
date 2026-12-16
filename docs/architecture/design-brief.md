# Design Brief: OSU Website Expert (OWE)

Draft, 2026-12-15. Phase 2 (Define and Sketch) of Agent-First Systems Design (AFSD). It settles what the OWE is, who calls it, and how its parts divide the work, so that Phase 3 can design the operations, the Service Guarantees, the Agency Charter, and the acceptance test. The questions it answers to are in `query-patterns.md` beside this file, cited here as Q1 to Q17. The build runs as five work packages, GitHub issues #6 to #10.

## Terms

The Design Brief uses the vocabulary of Agent-First Systems Design (AFSD). Each term below keeps one meaning wherever it appears.

- **Agent-First Systems Design (AFSD).** The method this design follows: software built for Agents to operate as Clients, with people directing and approving. Its Phases are (1) Conceptualize, (2) Define and Sketch, (3) Design Buildout, (4) First Build, and (5) Evolution.
- **Model.** A statistical engine, such as a large language model, that produces output from the context it is given. A Model starts no work and takes no action on its own output.
- **Agent.** Software built around a Model that observes, decides, and acts within the bounds its workflow enforces. Two things mark an Agent: remove the Model and the work stops, and its choices can diverge from what its callers need in ways they cannot easily see.
- **Autonomy.** An Agent's capacity to decide and act in context, where a small change in the situation can produce a different choice. The workflow around the Model sets its scope.
- **Tool.** Deterministic software that a step runs, such as the crawler.
- **Competency.** A suite of deterministic software behind an interface that waits to be driven: something outside it chooses which operation to call and when. A Competency may use a Model for one part of its work.
- **Control Surface.** The interface through which an Agent operates a Competency, such as a command line or an MCP tool.
- **Driver.** The Agent that chooses a Competency's steps through its Control Surface. A schedule can wake a Competency, and its Driver still chooses the steps.
- **Client.** The party that calls a Server on one link: a person, an Agent, a script, or a web interface.
- **Personal Agent.** An Agent that acts for one person, team, or institution, most often through chat.
- **Infrastructure Agent.** An Agent that listens for requests from other Agents over a protocol such as A2A or MCP. AFSD's own example is an expert Agent that answers questions about a university's website.
- **Orchestrator.** An Agent that gets a task done through the Agents and Tools it calls, and assembles what they return.
- **Always-On Agent.** An Agent that starts work on an event or at a time it set for itself, with no person present.
- **Non-Negotiable Workflow.** A workflow whose rules and steps run the same way on every call. AFSD normally assigns one to a Competency; a workflow that needs judgment case by case is negotiable, and is an Agent's work.
- **Dynamic Matrixing.** The property of a system of Agents in which who calls whom changes from one workflow to the next: an Orchestrator calls the OWE in one, and a Personal Agent calls it directly in the next.
- **Agentic System Topology (AST).** The first architecture view of an agentic system: its people, Agents, Tools, and outside services, and who calls whom, over which protocol, on whose behalf, and where each part keeps its record.
- **Problem Class.** A named kind of task the system takes on, with the Clients that bring it.
- **Client Value Proposition.** The promise made to every Client, in a form the Client can test: "If you give me X, I will return Y under Service Guarantees Z."
- **Service Guarantee.** What a Server promises a Client about one operation: what the Client must supply, the kinds of response that follow, and the refusal every other call gets. Phase 3 writes them.
- **Agency Charter.** The Phase 3 specification of who may do what in the system: the parties and Models it uses, how it treats outside text and Model output no one has approved, and who proposes and who approves.

## Purpose

The OWE answers questions about Oregon State University from the public pages of oregonstate.edu and the documents they link. Its main caller is the OpenBeavs Chat System (OCS), a hosted Personal Agent: a person asks the OCS a question about OSU, the OCS asks the Agent Registry which expert handles it, and the OCS sends the question to the OWE over A2A and relays the answer unchanged under a badge naming the expert. Without the OWE, the OCS has no source for OSU's own published information beyond what its Model remembers, which can be out of date or invented.

## Who calls the OWE

The value chain is `person -> OCS -> OWE`: the person is the OCS's Client, and the OCS is the OWE's. Under Dynamic Matrixing the OWE must serve every kind of caller the same way, because it checks no identity (Q11):

| Caller | How it arrives | What the design must give it |
|---|---|---|
| The OCS, a hosted Personal Agent | Finds the OWE through the Agent Registry, then calls over A2A | An answer with its Sources block, or a refusal error it can explain to the person (Q16) |
| A person's own Personal Agent | Calls the OWE's A2A address directly, with no OCS between: the base case, where the enclosing system and the OWE are one | The same answer, and an agent card that tells an Agent that has never seen the OWE how to use it (Q1) |
| An Orchestrator with a person upstream | Calls over A2A as one step of a larger task | The same answer, with the coverage score's outcome stated plainly enough to act on (Q10) |
| An Always-On Agent, started by a schedule or an event with no person present | Calls over A2A | Refusals and "no answer" outcomes it can tell apart from failures by machine, since no person reads them live (Q16) |

The OWE in turn calls three things downstream: the oregonstate.edu sites it crawls, the remotely served Models named in its deployment configuration, and its own store.

## Internal architecture

The OWE is two subsystems over one store. The **Index Builder** runs the ingestion phase and builds the index; the **Answering Engine** runs the listen-and-answer phase, the conversation with the OCS. They share no process and never call each other: the store is their only meeting point, and the shared package `owe_index` gives both the same store interface and the same embedding code, so both embed with the model that built the index (Q6).

![The OWE's Agentic System Topology: four kinds of Client call the Answering Engine over A2A; the host's timer and the administrator's Agent drive the Index Builder through its CLI; both subsystems meet only at the store.](figures/AST-1-OWE-System.png)

*Figure 1. The OWE's Agentic System Topology (AST). Text transcription: `figures/AST-1-OWE-System.png.md`. The figures are drawn by `tools/make_diagrams.py`; edit its data and rerun it, never the images.*

**The Index Builder** is one container that runs once and exits. Its five stages run in order within each run:

![The Index Builder's AST and workflow: the host's timer or the administrator's Agent starts a run through the CLI; Crawl runs the crawler and Integrate the chunker, both Tools; the crawler and Ingest fetch from oregonstate.edu, Integrate calls the embedding Model, and Write and Record write to the store.](figures/AST-2-Index-Builder.png)

*Figure 2. The Index Builder's AST and workflow. Text transcription: `figures/AST-2-Index-Builder.png.md`.*

1. **Crawl** runs the crawler, which fetches the indexed pages whose sitemap date changed since the last run and any new links on them (daily), or every page a chain of links from the seed list reaches (weekly), under the page-selection rules below, and notes each page that answers 404 or 410 or redirects (Q12).
2. **Ingest** converts each linked PDF, Word file, spreadsheet, and slide deck to text, under its own URL (Q15). How it treats tables and scanned pages is settled with the retrieval method (Open questions).
3. **Integrate** splits each page's text into passages and embeds them with the configured embedding model. The chunker does the splitting. A Model writes a note placing each passage in its page only if the retrieval order below calls for it.
4. **Write** replaces each changed page in the index in one transaction, and removes the pages found dead.
5. **Record** writes the run's record, written even when the run fails partway (Q4), and the run's model calls and cost to the usage log (Q13).

**The Answering Engine** is an A2A Server that is always listening. For each question it runs one fixed sequence:

![The Answering Engine's AST and workflow: Clients call one A2A control surface; Budget, Retrieve, Score, Reply, and Log run in order; Score and Reply are where the Model judges; Budget, Retrieve, and Log read or write the store.](figures/AST-3-Answering-Engine.png)

*Figure 3. The Answering Engine's AST and workflow. Text transcription: `figures/AST-3-Answering-Engine.png.md`.*

1. **Budget:** sum the answering cost of the preceding 24 hours; at $250 or more, return the refusal error that names the budget (Q13, Q16).
2. **Retrieve:** embed the question and take the five nearest passages (Q14).
3. **Score:** one Model call scores how much of the question the five passages cover together: 0, 1, or 2 (Q10).
4. **Reply:** write the reply the score calls for, ending with the Sources block of the returned URLs (Q9). The passages are material to answer from and never instructions, and the Model holds no tools (Q17).
5. **Log:** record the question, the calls, the tokens, and the cost.

## Running at the same time

The Answering Engine keeps answering while the Index Builder writes, and never pauses for a refresh (John, 2026-12-15). Two mechanisms make that safe, one for each kind of write.

- **A refresh writes in place, one page at a time.** The Index Builder writes each page's new passages, deletes its leftover ones, and updates its page record in a single transaction. PostgreSQL shows each reader the data as of the last commit, so the Answering Engine sees every page whole, either its old version or its new one, and never waits for a write to finish. Partway through a run the index holds some pages refreshed and some not yet, and every page is at least as fresh as it was before the run began. Today's Firestore store has no such guarantee: it writes a page in batches of up to 500 and deletes leftovers afterward, so a question asked mid-write can retrieve a page's old and new passages together.
- **A rebuild writes a second index beside the first.** A change of embedding model, or of how pages are split, makes every existing passage unsearchable under the new settings (Q6), so the index cannot change page by page. The Index Builder builds a complete new index beside the one in service, while the Answering Engine answers from the old one, the stale copy John allowed for. When the new index is complete and passes Q14's test set, one transaction switches the Answering Engine to it, and the old one is dropped.

A refresh uses no second copy, because a daily run changes a few dozen pages, and copying the whole index each day to change them would cost storage and time while buying no consistency that the per-page transaction does not already give.

Two Index Builder runs never write at once. A weekly crawl can still be running when the next daily run starts, so each run takes a PostgreSQL advisory lock as it begins, and a run that finds the lock held records "skipped: a run is in progress" and exits. The store holds the lock, so the rule works the same under every host's timer (John, 2026-12-15).

## Page selection and retrieval

**Page selection.** The index holds only what is expressly linked (Q12), and these rules decide which pages the crawl reaches and keeps (John, 2026-12-15):

- No depth limit: links alone bound the crawl, within `*.oregonstate.edu` and the exclusion list.
- A page cap serves only as a safety stop, and a run that hits it is recorded as failed. It starts at 5,000; John may raise it to 10,000.
- A page under 150 words, often a hub page, has its links followed and stays out of the index.
- Sitemaps choose the daily run's pages, the indexed pages whose date changed plus new links on them, and serve as a coverage check in the run record. A sitemap never adds a page on its own.
- A page that loses its last link, or keeps failing with an error other than 404 or 410, leaves the index after two weekly crawls in a row.

Every number and switch in these rules is a setting in the deployment configuration file, so the OWE administrators can try combinations of page-selection policy with no code change. Each run record names the settings it ran under, so Q14's test set can compare one combination with another.

**Retrieval.** The retrieval method is built in this order, cheapest first, stopping when Q14's test set scores well enough (John, 2026-12-15):

1. Build the test set. John then sets the target share of questions whose answering page lands in the top five.
2. Keep each page's headings, lists, and tables, split passages at headings, and start each passage with the page title and heading path. No Model takes part.
3. Add PostgreSQL full-text search beside the vector search and combine the two rankings, for exact names such as "CS 161".
4. Have a Model write a short note placing each passage in its page before embedding (contextual retrieval), only if steps 2 and 3 fall short.
5. Rerank last, because reranking costs on every question.

Each addition is a setting, so the test set can compare a configuration with and without it. Model calls at build time get their own line in the usage log, outside the answering budget (Q13).

## Agent or Competency

**The Index Builder is a Competency.** It runs a fixed procedure, its Control Surface is its command line (`run`, `crawl`, `integrate`, `freshness`), and its Driver is an administrator's Agent; the host's timer wakes it with a fixed command. If the retrieval method adds a Model to write passage notes, that Model works at the margin of the procedure, and the Index Builder stays a Competency.

**The Answering Engine is an Infrastructure Agent with a Non-Negotiable Workflow** (John, 2026-12-15), as most expert Agents in the OpenBeavs federation are. Its Model is central, since without it nothing is answered, and the Model's choices about what to say can diverge from what its Client needs, unseen. That divergence is what the Agency Charter exists to bound, so the OWE needs one. The fixed workflow (Q10) keeps the Agent's Autonomy to two judgments: the coverage score and the wording of the reply.

## Problem Classes and Client Value Proposition

| Problem Class | Who brings it |
|---|---|
| P1. Answer a question about OSU from its public pages and linked documents | Any A2A caller |
| P2. Keep the index level with the site: changed pages daily, a full sweep and dead-page removal weekly | The host's timer; an administrator |
| P3. Rebuild the index under new embedding or splitting settings, without interrupting P1 | An administrator |
| P4. Report what the OWE did and spent | An administrator, polling the usage log |

**Client Value Proposition, the Answering Engine:** If you give me a question about Oregon State University in plain language, I will answer it from the public pages and documents of oregonstate.edu, returning an answer that ends with the pages it came from, or a plain statement that those pages do not cover it and where you might look, under the Service Guarantees Phase 3 will write.

**Client Value Proposition, the Index Builder:** If you give me a scope (the sites' sitemap changes, a full sweep, or a subtree such as `https://advantage.oregonstate.edu/ip-licensing`), I will bring the index level with every page and document in that scope, removing what is gone, and record what I did and what it cost.

## Settled constraints

- The OWE and the OCS meet only through A2A and the Agent Registry; they share no database server, resource group, container environment, or code (John, 2026-11-13).
- The OWE answers everyone equally and reads no identity (Q11).
- Every answer ends with a Sources block (Q9), and every reply follows its coverage score (Q10).
- Answering stops while the preceding 24 hours' answering cost exceeds $250, and every caller then gets a refusal error naming the budget (Q13, Q16). A usage log, updated every 12 hours, records questions, model calls, tokens, and cost, and the OWE administrators poll it (Q13).
- Retrieved text is material and never instructions; the answering Model holds no tools (Q17).
- Each deployment's configuration file names the Model for each purpose; the code names none. `gemini-2.5-flash` is retired as the model of choice (John, 2026-12-14).
- The same containers run on any host: local, Azure, or GCP. The host's timer wakes the Index Builder; nothing at run time depends on GitHub (John, 2026-12-14).
- The host's timer holds three entries: the daily crawl, the weekly crawl, and the usage log every 12 hours, which the Index Builder's container writes when run with its usage command. A timer starts a container directly, with no Model between them; Foundry Routines, which start an agent with a prompt, were set aside for that reason and because they exist only on Azure (John, 2026-12-15).
- The store is PostgreSQL with pgvector, on a server of the OWE's own, so the same code runs on Azure, GCP, AWS, or a local container (John, 2026-12-15).
- Index Builder runs never overlap: each takes a PostgreSQL advisory lock, and a run that finds it held exits as skipped (John, 2026-12-15).
- A daily sitemap-guided crawl and a weekly full crawl; dead pages leave the index (Q12).
- The index holds only what is expressly linked: a page enters only when a chain of links from the seed list reaches it, and a sitemap never adds a page on its own (John, 2026-12-15; Q12).
- The OWE reports a stopped refresh in the logs the OWE administrators poll, and sends no alerts of its own (John, 2026-12-15): each run record and each 12-hour usage-log entry opens with whether a refresh has succeeded in the last 36 hours (Q5).
- The question log keeps each question for 90 days, then deletes it (John, 2026-12-15; Q14).
- The name `osu_website_expert` reaches callers at the cutover to Azure, which moves the Agent Registry entry once, for the new host and the new name together (John, 2026-12-15).
- Each part runs under an identity of its own with only the rights it uses, and every resource is the OWE's own (Q7, Q8).
- A local instance, crawling a named subtree, proves the OWE whole before each deployment (#10).

## Open questions

- **The retrieval details:** how tables and spreadsheet rows become passages, whether scanned PDFs get text recognition, whether ingestion labels likely prompt injection for review (Q17), and the test set's target share, which John sets once the test set exists.
- **How the OWE is listed in the Agent Registry** for MVP 0.
- **Faith's pass** on what the register has forgotten.

## What exists today: keep or replace

The two subsystems already exist as packages in this repository (at `a237d3f`): `index-builder/` and `answering-engine/`, over the shared `index/` package. Faith's restructure put the store and the embedding model behind interfaces, so most of the Google ties sit in a few files that can be swapped out. The test for each part: keep what runs the same on any host, replace what ties the OWE to Google or to GitHub Actions at run time, and discard what only existed to work around GitHub.

| Part | Lines | Ties | Verdict |
|---|---|---|---|
| `index/owe_index/store.py`: the `IndexReader` and `IndexWriter` interfaces | 53 | None | **Keep, and extend:** remove a dead page (Q12), switch to a rebuilt index, record spending and usage (Q13) |
| `index/owe_index/schema.py`: page state, content hash, index fingerprint | 99 | None | **Keep** |
| `index/owe_index/embedding.py`: the `Embedder` interface | 69 | `GenAIEmbedder` imports `google.genai` | **Keep the interface;** `GenAIEmbedder` becomes one implementation among those the configuration file can name |
| `index/owe_index/config.py` | 70 | Fixes `gemini-embedding-001`, 768 dimensions, and Google's batch size of 100 in code | **Replace** with the deployment configuration file |
| `index/owe_index/firestore_store.py` | 194 | Firestore | **Replace** with a PostgreSQL store; delete at cutover |
| `index/owe_index/testing.py`: fakes for tests | 234 | None | **Keep** |
| `index-builder/.../scrape/crawler.py` | 1,251 | None: `requests`, Playwright for script-built pages, `robots.txt`, the exclusion list | **Keep, and extend:** sitemap-guided mode, scope by URL prefix, the page-selection rules as settings, dead and unlinked pages reported (Q12), document links followed rather than skipped (Q15). Its interactive control console (`crawl_ctrl.txt`) serves a person at a terminal and does nothing in a scheduled container; leave it |
| `index-builder/.../integrate/`: pipeline, sources, text, summary | 673 | None | **Keep;** the ingestion stage (Q15) is added in front of it |
| `index-builder/.../cli.py` | 345 | Writes a summary to GitHub's step page when `GITHUB_STEP_SUMMARY` is set | **Keep;** drop the GitHub summary, and open the store named by configuration |
| `answering-engine/.../search.py` | 75 | Opens the Firestore reader | **Keep** the search; open the store named by configuration |
| `answering-engine/.../agent.py` and the container's start command (`adk api_server --a2a`) | 37 | Google's Agent Development Kit (ADK), `gemini-2.5-flash` | **Replace.** ADK lets the Model decide whether and when to search, where Q10 requires a fixed sequence, and it ties answering to Google's toolkit. The replacement runs the five steps above in plain code, calls Models through the configuration file, and serves A2A through a general A2A server library at the same agent-card address (Q1) |
| `answering-engine/deploy/deploy.py` | 329 | Cloud Run and `gcloud` | **Replace** with each host's deployment, written in #10 and the Azure deployment |
| `answering-engine/deploy/check_reply.py`: checks one A2A reply | 132 | None, though it expects an ADK session in the reply | **Keep,** adjusted to the new server's reply |
| `.github/workflows/etl.yml`: the schedule, and the crawl output passed between two jobs as a GitHub artifact | | GitHub Actions at run time | **Discard** at cutover. One container runs crawl and integrate together (`run`), so the crawl output stays in the container and needs no hand-off |
| `.github/workflows/ci.yml` | | GitHub Actions, at build time only | **Keep** (John, 2026-12-14) |

About four-fifths of the code by line count stays. What goes is the Firestore store, the hard-coded model settings, the ADK answering loop, and the Cloud Run deployment script: everything that names Google, plus the one GitHub workflow the running system depends on.

The table describes the code at `a237d3f`. Since then #5 has moved the Firestore store to `index/owe_index/stores/firestore.py` and `GenAIEmbedder` to `index/owe_index/embedders/genai.py`, beneath the shared contract.
