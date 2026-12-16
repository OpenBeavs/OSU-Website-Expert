# Index Builder: AST and workflow

Text transcription of `AST-2-Index-Builder.png`, written by `../tools/make_diagrams.py` from the data that draws the figure. The Competency that the host's timer or an administrator runs: one run, then exit. Design Brief, 2026-12-15.

**Boundary:** Index Builder (Competency): a fixed procedure; the stages always run in this order

## Boxes

- **OWE administrator** (Person).
- **Host timer** (Outside service, host service, or file). daily: sitemap; weekly: full
- **Personal Agent** (Agent). of the OWE administrator
- **CLI control surface: run, crawl, integrate, freshness** (Control surface).
- **1 Crawl** (Workflow step, in the color of its subsystem). Daily: indexed pages whose sitemap date changed. Weekly: every linked page. Notes 404, 410, redirects (Q12).
- **2 Ingest** (Workflow step, in the color of its subsystem). Linked PDF, Word, spreadsheet, and slides to text, each under its own URL (Q15).
- **3 Integrate** (Workflow step, in the color of its subsystem). Split into passages; embed each with the configured Model.
- **4 Write** (Workflow step, in the color of its subsystem). Each changed page in one transaction; dead pages removed. A rebuild writes a second index.
- **5 Record** (Workflow step, in the color of its subsystem). The run record, even on failure (Q4); Model calls and cost to the usage log (Q13).
- **Crawler** (Tool). follows links; page policy
- **Chunker** (Tool). splits passages
- **oregonstate.edu** (Outside service, host service, or file). pages, sitemaps, linked documents
- **Model providers** (Outside service, host service, or file). embedding Model
- **Store** (Store). index, run records, usage log; read by the Answering Engine throughout

## Arrows

- OWE administrator -> Personal Agent (Request): directs
- Host timer -> CLI control surface (Request): wakes: run
- Personal Agent -> CLI control surface (Request): by hand: any command
- CLI control surface -> 1 Crawl (Request): starts a run
- 1 Crawl -> 2 Ingest (Request): passes the work to the next step
- 2 Ingest -> 3 Integrate (Request): passes the work to the next step
- 3 Integrate -> 4 Write (Request): passes the work to the next step
- 4 Write -> 5 Record (Request): passes the work to the next step
- 1 Crawl -> Crawler (Request): runs its Tool
- Crawler -> oregonstate.edu (Request): fetches sitemaps and pages
- 2 Ingest -> oregonstate.edu (Request): fetches linked documents
- 3 Integrate -> Chunker (Request): runs its Tool
- 3 Integrate -> Model providers (Request): embeds
- 3 Integrate -> Model providers (Not yet settled): context notes: only if the test set needs
- 4 Write -> Store (Reads or writes records in the store): one transaction per page
- 5 Record -> Store (Reads or writes records in the store): writes the run record and usage

## Notes

- Its Driver, the administrator's Agent, chooses the command and the scope; the timer wakes it with a fixed command.
