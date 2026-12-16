# Query Patterns: OSU Website Expert (OWE)

The questions the OWE must be able to answer, gathered before its redesign for Azure, in Phase 1 of AFSD (`design-brief.md`, "Terms"). Each pattern records what the structure must hold to answer it and how well today's structure does. Today's structure is the system on Google Cloud and GitHub Actions as of `main` at `a237d3f` (2026-12-14). Ratings are provisional: one observed use can overturn a Yes.

Terms: **the store** is the database (Firestore today, PostgreSQL with pgvector planned); **the index** is the OWE's content in it, each page's passages with their text, URL, and embedding, plus a record per page; **the store's vector index** is the search structure the store keeps over the embeddings by itself.

A **posed** pattern is a guess about use, recorded as written and left unanswered. An **observed** pattern was raised by a real event, cited to the OWE project's history (HISTORY), which John keeps outside this repository.

## Calling the OWE

### Q1. Can a client that has never seen the OWE find it and get an answer?

- **Source.** Observed: Faith's A2A test returned nothing (HISTORY, 2026-11-13). The agent card answered at `/.well-known/agent-card.json` and returned 404 at `/.well-known/agent.json`, and the local and deployed entry points served different cards.
- **Demand.** One agent card, at one documented address, served identically by every deployment; an Agent Registry entry pointing at it; a full A2A question answered end to end in the acceptance test.
- **Rating.** Partly. CI compares the served card with production's, and the session fix (`5995f47`) is not deployed. How an agent is listed in the Registry is still open.

### Q2. Will the first question after an idle stretch be answered before the caller gives up?

- **Source.** Observed: a cold start of 17.6 seconds on Cloud Run, against 0.16 seconds warm (HISTORY, 2026-11-13).
- **Demand.** A maximum response time stated in the Service Guarantees, and the cold start measured on each deployment against it.
- **Rating.** No.

### Q9. Which pages did this answer come from?

- **Source.** Posed by Claude, 2026-12-14: "Which pages did this answer come from, and when was each one last fetched?" John's requirement in reply: the OWE writes its summary, then lists at the bottom a Sources block of all five URLs the search returned.
- **Demand.** Every answer ends with a Sources block listing every page the search returned, each URL once, so the block holds one to five URLs; no dates (John, 2026-12-14). The search tool passes the URLs to the model intact.
- **Rating.** No. The model is instructed to end with one source URL and no Sources header (`answering-engine/owe_answering_engine/agent.py`).

### Q10. Do the pages found answer the question, wholly, partly, or not at all?

- **Source.** Posed by Claude, 2026-12-14: "What should the OWE say when oregonstate.edu doesn't cover the question?" John's design in reply: a fixed workflow retrieves the top five hits, then a first model call reads them together (the pages concatenated) and scores their coverage of the user's question as 0 (no part), 1 (some parts), or 2 (all parts). Observed the same day, in the OCS: asked "How does OSU recommend flossing a cat's teeth," the OWE said it found no specific information, pointed to oregonstate.edu, and gave `https://vetmed.oregonstate.edu`, under the badge "Answered by osu_rag_agent."
- **Demand.** A coverage score from 0 to 2 computed for every question, before any answer is written, from the retrieved passages taken together, and one behavior per score (John, 2026-12-14). Score 2: the answer, then the Sources block (Q9). Score 1: the answer to the covered parts, one sentence naming the part not covered, then the Sources block. Score 0: one sentence saying the OWE has no answer, then suggestions of where the user might find one independently, drawn only from the sites of the pages the search returned and never from the model's memory, which can invent URLs; no Sources block.
- **Rating.** No. The model decides alone whether the passages fit, with no score, and the search returns five passages whether or not any fits.

### Q14. Does the search return the pages that answer the question?

- **Source.** Posed by Claude, 2026-12-14, after noting that every other pattern assumes the search works and that Q10's coverage score cannot tell a gap in the site from a search that missed. Accepted by John the same day.
- **Demand.** A fixed set of test questions, each paired with the pages known to answer it, run against every index build and every change to chunking, embedding, or retrieval, reporting the share of questions whose answering page lands in the top five. Questions come from Q13's question log, real questions people asked, and a person who knows OSU marks the pages that answer each. The log holds question text, which users may fill with personal details, so it stays in the OWE's own store and is deleted after 90 days (John, 2026-12-15).
- **Rating.** No. Nothing measures whether the search finds the right pages.

### Q11. Does the answer depend on who asked?

- **Source.** Posed by Claude, 2026-12-14: "Does the OWE ever need to know who asked?" John's answer: the OWE answers everyone equally; no authentication is required or even checked.
- **Demand.** The answer to a question is the same for every caller, signed in, anonymous, or an agent calling directly; the OWE reads no identity and checks no credential.
- **Rating.** Yes. The OWE ignores the identity each request carries.

### Q17. Can text on an oregonstate.edu page change what the OWE says or does?

- **Source.** Posed by Claude, 2026-12-15, while asking what had been forgotten. Many people across OSU can publish pages on oregonstate.edu, Q15 adds linked documents anyone with upload rights can post, and the retrieved passages enter the answering model's prompt directly. John accepted Claude's recommendation the same day.
- **Demand.** Retrieved text is material to answer from and never instructions, and the design bounds what a hostile page can do to misleading text in one answer (John, 2026-12-15): the answering model holds no tools and takes no action beyond writing its reply, and the Sources block lists only URLs the search returned. Q14's test set includes a planted page carrying instructions, run against every build. Whether ingestion also flags likely injection is settled with the retrieval method (`design-brief.md`, "Open questions").
- **Rating.** No. Nothing separates retrieved text from instructions, and nothing tests the model against a hostile page.

## Keeping the knowledge current

### Q3. How old is the knowledge behind an answer?

- **Source.** Observed: the index stood frozen from 2026-07-09 to 2026-11-18 while the OWE kept answering, and most of it still dates from February and March 2026 (HISTORY, 2026-11-13 and 2026-11-18 to 2026-12-02).
- **Demand.** For each page, the date it was last fetched and last indexed; for the index, the finish time of the last successful full refresh; both readable by a caller.
- **Rating.** Partly. Chunks carry `last_crawled` and pages `last_indexed`, and `owe-index-builder freshness` reports the last full refresh, but no caller of the OWE can see either.

### Q4. Did the last refresh finish, and how much of the site did it cover?

- **Source.** Observed: runs reported green while embedding only the seed list, and seven of ten scheduled runs from 2026-12-04 were cancelled at GitHub's six-hour limit (HISTORY, 2026-12-14).
- **Demand.** A record for every run, written even when the run is killed from outside: start, finish, outcome, scope (full, limited, or seeds), and pages offered, updated, unchanged, and failed.
- **Rating.** Partly. Run records hold outcome and scope, but a run killed from outside writes no record.

### Q5. Who learns that the refresh has stopped, and how soon?

- **Source.** Observed: GitHub disabled the schedule for inactivity and no one knew for four months (HISTORY, 2026-11-13).
- **Demand.** A stopped refresh shows in the logs the OWE administrators poll (John, 2026-12-15): each run record and each 12-hour usage-log entry opens with whether a refresh has succeeded in the last 36 hours. The OWE sends no alerts of its own, since no paging or email system stands ready to carry them.
- **Rating.** No. The `freshness` command exists, and nothing runs it or tells anyone.

### Q12. Is any page in the index gone from the site?

- **Source.** Posed by Claude, 2026-12-14: "What does the index cover, and what happens to a page removed from oregonstate.edu?" John dropped the coverage half: the OWE does not answer questions about its internal data. On removal: the weekly full crawl identifies failed and dead pages and removes them from the index.
- **Demand.** The weekly full crawl compares the pages it reached with the pages the index holds, and removes from the index the passages and page record of each page found dead (John, 2026-12-14): at once for HTTP 404 or 410; after two consecutive weekly sweeps for any other failure, such as a timeout or a server error; and for a redirect, the new address is indexed and the old one removed. The index holds only what is expressly linked (John, 2026-12-15): a page or document enters the index only when a chain of links from the seed list reaches it, so a page listed in a sitemap but linked from nowhere stays out, and a page that loses its last link leaves the index like a dead one.
- **Rating.** No. The index builder replaces a changed page's passages and deletes those left over when a page shrinks, but nothing removes a page that has disappeared.

### Q15. Can the OWE answer from documents linked on oregonstate.edu?

- **Source.** Posed by Claude, 2026-12-14: "Can the OWE answer from documents linked on oregonstate.edu, such as PDFs, Word files, and spreadsheets?" Claude recommended PDFs with real text only, adding Office files if Q14's test set showed a need. John's answer: yes, the OWE answers from documents linked on oregonstate.edu, such as PDFs, Word files, and spreadsheets, which needs an ingestion stage in front of the index.
- **Demand.** An ingestion stage that converts each linked document to text before it is split into passages and embedded, each document indexed under its own URL so it can appear in the Sources block (John, 2026-12-14). How tables and spreadsheet rows become passages, and whether scanned PDFs get text recognition, are settled with the retrieval method (`design-brief.md`, "Open questions").
- **Rating.** No. The crawler skips every link ending in `.pdf`, `.doc`, `.docx`, `.xls`, `.xlsx`, `.ppt`, or `.pptx` (`SKIP_EXTENSIONS` in `index-builder/owe_index_builder/scrape/crawler.py`), so it indexes web pages only.

## Keeping the parts consistent

### Q6. Do the index builder and the answering engine embed with the same model?

- **Source.** Observed: the embedding model was defined in two places, and ODK defined a third copy (HISTORY, 2026-11-13 and 2026-12-14).
- **Demand.** The index records the model and dimension that built it, and the answering engine refuses to answer when its configured model differs.
- **Rating.** Partly. One definition in `owe_index` serves both parts, and each page records an `index_fingerprint` of its embedding and chunking settings, but the answering engine never checks it.

## Running a deployment

### Q7. Where does each part of this deployment run, under which identity, with which secrets and models?

- **Source.** Observed: the Google Cloud project ID was known only from a repo secret until `docs/operations.md` recorded it (HISTORY, 2026-11-18 to 2026-12-02); a downloadable service-account key; the answering engine running as an identity with Editor on the whole project (HISTORY, 2026-12-14).
- **Demand.** A configuration file paired with each deployment naming its host, the identity of each part, its secrets by name, and its model for each purpose; each part's identity limited to what that part does.
- **Rating.** Partly. `docs/operations.md` records the Google Cloud deployment by hand, and the identities are broader than the parts need.

### Q8. Which cloud resources belong to the OWE, and which to something else in the same account?

- **Source.** Observed: the OWE shares the Google Cloud project `osu-genesis-hub` with OpenBeavsV2 (HISTORY, 2026-12-14).
- **Demand.** Every resource the OWE uses is labeled as the OWE's, or sits in a group of the OWE's own.
- **Rating.** No.

### Q13. What did the OWE do and spend each day?

- **Source.** Posed by Claude, 2026-12-14: "What does each question and each refresh cost, and what is the most the OWE can spend in a day?" Claude recommended a daily dollar budget on answering, enforced inside the OWE. John first declined a limit and asked for a daily report and log, which on 2026-12-15 he made a usage log the OWE administrators poll, then set a budget of $250 per day, and on 2026-12-15 confirmed it as a hard stop over any 24-hour period, with the cost that someone spending $250 on questions can shut the OWE off for everyone for up to a day.
- **Demand.** A usage log, updated every 12 hours, of the questions answered and the model calls, tokens, and cost of answering them and of each refresh, with every period the budget stopped answering (John, 2026-12-14 and 2026-12-15). The OWE sends it to no one: the OWE administrators poll it, and an administrator needs nothing beyond read access to find it. A budget of $250 on answering in any 24-hour period (John, 2026-12-14 and 2026-12-15), which the OWE enforces itself: it records each call's cost in the store, computed from the tokens the model reports and the prices in the deployment configuration file, and before answering sums the cost of the preceding 24 hours. While that sum exceeds $250 it refuses each question with an error (Q16); answering resumes on its own as the oldest spending passes out of the 24 hours. Real use stays far below it, about 100,000 questions a day at today's cost per question, so the budget stops only a runaway. The index builder's calls are logged and fall outside the budget, so a refresh can never use up the day's answering.
- **Rating.** No. Nothing counts calls, tokens, or cost. Cloud Run allows up to 100 instances, and the only ceiling on spending is the API key's own rate limit, which no one has recorded.

### Q16. Who learns that the OWE has stopped answering for its budget, and how soon?

- **Source.** Posed by Claude, 2026-12-15, after Q13's budget was set as a hard stop. John's answer: the OCS learns at once, from a refusal error, and decides how to handle it with the user.
- **Demand.** While the budget stops answering, the OWE returns to every caller an A2A error that names the budget as the cause, distinct from a failure, so the OCS can tell the two apart (John, 2026-12-15). What the user then sees is the OCS's decision, made in OpenBeavsV2.
- **Rating.** No. The OWE has no budget, and an error from it today cannot say why it failed.
