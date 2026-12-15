# OWE: Agentic System Topology (AST)

Text transcription of `AST-1-OWE-System.png`, written by `../tools/make_diagrams.py` from the data that draws the figure. Who calls whom, over which protocol, and where each part keeps its record. Design Brief, v2026-1215.

**Boundary:** OWE deployment: one host (local, Azure, or GCP) Every resource in it is the OWE's own

## Boxes

- **Person (OSU user)** (Person).
- **Person** (Person).
- **Person upstream** (Person).
- **OWE administrator** (Person).
- **Agent Registry** (Agent). Infrastructure Agent that lists experts
- **OCS** (Agent). OpenBeavs Chat System: hosted Personal Agent
- **Personal Agent** (Agent). a person's own, calling directly
- **Orchestrator** (Agent). the OWE is one step of a larger task
- **Always-On Agent** (Agent). runs with no person present
- **Personal Agent** (Agent). of the OWE administrator
- **A2A: agent card and message endpoint; no identity read (Q11)** (Control surface).
- **Answering Engine** (Agent). Infrastructure Agent: always listening; one fixed workflow per question Budget -> Retrieve -> Score -> Reply -> Log The Model judges in Score and Reply only
- **Host timer** (Outside service, host service, or file). daily and weekly
- **CLI: run, crawl, integrate, freshness** (Control surface).
- **Index Builder** (Competency). Competency: one run, then exit Crawl -> Ingest -> Integrate -> Write -> Record
- **Deployment configuration file** (Outside service, host service, or file). host, identities, secrets by name, the Model and price for each purpose; read by both subsystems
- **Store (the OWE's own)** (Store). index: passages, embeddings, page records run records, usage log, question log, spending record
- **Model providers** (Outside service, host service, or file). remotely served Models, named in the deployment configuration file
- **oregonstate.edu** (Outside service, host service, or file). pages, sitemaps, linked documents

## Arrows

- Person (OSU user) -> OCS (Request): directs
- Person -> Personal Agent (Request): directs
- Person upstream -> Orchestrator (Request): directs
- OWE administrator -> Personal Agent of the OWE administrator (Request): directs
- OCS -> Agent Registry (Request): A2A: which expert?
- Agent Registry -> A2A control surface (Not yet settled): lists the OWE's agent card (how: open, MVP 0)
- OCS -> Answering Engine (A2A) (Request): A2A
- Personal Agent -> Answering Engine (A2A) (Request): A2A
- Orchestrator -> Answering Engine (A2A) (Request): A2A
- Always-On Agent -> Answering Engine (A2A) (Request): A2A
- Host timer -> Index Builder (CLI) (Request): wakes
- Personal Agent of the OWE administrator -> Index Builder (CLI) (Request): by hand
- Answering Engine -> Store (Reads or writes records in the store): reads the index; writes spending, usage, and questions
- Index Builder -> Store (Reads or writes records in the store): writes the index, run records, and usage
- Answering Engine -> Model providers (Request): embedding and answering calls
- Index Builder -> Model providers (Request): embedding calls
- Index Builder -> oregonstate.edu (Request): fetches pages, sitemaps, documents

## Notes

- a schedule or an event wakes it
