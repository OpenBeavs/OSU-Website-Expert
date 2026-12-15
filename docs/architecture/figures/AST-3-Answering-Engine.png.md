# Answering Engine: AST and workflow

Text transcription of `AST-3-Answering-Engine.png`, written by `../tools/make_diagrams.py` from the data that draws the figure. The Infrastructure Agent that listens on A2A and runs one fixed workflow per question. Design Brief, v2026-1215.

**Boundary:** Answering Engine (Infrastructure Agent): one fixed workflow per question

## Boxes

- **OCS** (Agent). hosted Personal Agent
- **Personal Agent** (Agent). calling directly
- **Orchestrator** (Agent). with a person upstream
- **Always-On Agent** (Agent). no person present
- **A2A control surface: agent card at /.well-known/agent-card.json, and the message endpoint** (Control surface).
- **1 Budget** (Workflow step, in the color of its subsystem). Sum the answering cost of the last 24 hours. Over $250: refuse (Q13).
- **2 Retrieve** (Workflow step, in the color of its subsystem). Embed the question. Take the five nearest passages (Q14).
- **3 Score** (Workflow step, in the color of its subsystem). Coverage of the question by the five together: 0, 1, or 2 (Q10). Badge: Model judges.
- **4 Reply** (Workflow step, in the color of its subsystem). Write the reply the score calls for; end with the Sources block (Q9). Badge: Model judges.
- **5 Log** (Workflow step, in the color of its subsystem). Question, Model calls, tokens, and cost.
- **Store** (Store). reads: the index, the spending record writes: usage log, question log, spending
- **Model providers** (Outside service, host service, or file). embedding Model and answering Model, named in the deployment configuration file

## Arrows

- OCS -> A2A control surface (Request): A2A
- Personal Agent -> A2A control surface (Request): A2A
- Orchestrator -> A2A control surface (Request): A2A
- Always-On Agent -> A2A control surface (Request): A2A
- 1 Budget -> 2 Retrieve (Request): passes the work to the next step
- 2 Retrieve -> 3 Score (Request): passes the work to the next step
- 3 Score -> 4 Reply (Request): passes the work to the next step
- 4 Reply -> 5 Log (Request): passes the work to the next step
- A2A control surface -> 1 Budget (Request): question
- 1 Budget -> A2A control surface (Request): refusal error (Q16)
- 4 Reply -> A2A control surface (Request): answer and Sources block
- 1 Budget -> Store (Reads or writes records in the store): reads the 24-hour spending total
- 2 Retrieve -> Store (Reads or writes records in the store): reads the five nearest passages
- 2 Retrieve -> Model providers (Request): embeds the question
- 3 Score -> Model providers (Request): scores
- 4 Reply -> Model providers (Request): writes the reply
- 5 Log -> Store (Reads or writes records in the store): writes question, calls, tokens, cost

## Notes

- Steps 1, 2, and 5 are code. The Model judges only in steps 3 and 4, holds no tools, and reads passages as material, never as instructions (Q17).
- Never waits on the Index Builder's writes
