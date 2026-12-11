# Build plan

| Step | Build | Done when | Status |
| --- | --- | --- | --- |
| 0 | Repo, rules, environment, synthetic data | Rules and test data are in place | Done |
| 0.5 | ABP CCDS v2 structure (Anthropic SDK variant), config loader, `llm_clients` (Foundry + LiteLLM via abp-ai-client), item source switch, expanded synthetic data | Offline tests pass with fake clients; CLI lists items from config | Done |
| 1 | Claim extraction: one structured-output call; code verifies quotes and assigns part and role from the key | One synthetic item becomes claims tagged by part, role and topic | Done |
| 2 | Evidence library search as tools (MCP as a transport over them) | Quoted citations pass a word-for-word code check | Done |
| 3 | Code checks and rubric routing | Planted tenfold and unit errors (ITEM-002, ITEM-005) are caught by code | Done |
| 3b | Age restrictions by code, high-risk signals by code, claim kinds (patient details skipped, with a backstop), committee memo | ITEM-007 and ITEM-008 route urgent; patient details stop reaching content specialists | Done |
| 3c | Scoring harness (scoring half of step 6, pulled forward) and edge-case items (no weight, overdue source, two drugs in one option) | Every run is scored against ground truth; the safety gate (no under-routing, nothing verified on an overdue source) passes | Done |
| 4 | Pipeline (plain Python, not an LLM coordinator), blind answer pass, two reviewers from different vendors | Disagreement escalates; a failed reviewer routes to a person, never silent | Done |
| 4b | Tavily web search: judge `search_web` tool for currency flags, query guard, library currency sweep | No item wording leaves in a query; only trusted domains are searched; a web page never changes a status; every flag is checked word for word and routes to a person; a high-risk claim with no web search sent is needs_review; the sweep only creates curator tasks | Built; judge loop run live on ITEM-002 |
| 4c | Harmful distractors: harm if chosen from code dose and age checks and both reviewers | Every distractor is rated; harmful ones are listed on the item with sources; a severe one keeps the item out of logged_with_sampled_audit; item risk unchanged | Built; live on ITEM-001 and ITEM-008 (reviewer_b proxy down) |
| 4d | Telemetry: every AI interaction (model call, tool-loop turn, web search, failures included) to Application Insights (metadata only) and SQL Server (full record) | Each interaction is recorded once with run, item and claim, models, tokens, latency, cost and status; no item text reaches App Insights; a telemetry failure never stops a review | Built; live 2026-12-05 to App Insights and SQL Server on DevOps02 (smoke-test, judge-claims ITEM-002) |
| 4e | Results store: every item review in SQL Server with what it was based on | Each review is stored whole (route, risk, every claim, finding and failed step) with the item text and its hash, and each run with the rubric, prompts and config in force; joins to telemetry by run id; a review is never lost silently | Built; live 2026-12-07 on DevOps02 (review-items ITEM-002) |
| 4f | Human decisions on stored reviews | A named person records verdict, action and rationale on a review (or one claim or finding); rubric rules decide who may decide; decisions are append-only with the hashes of what was seen; a queue lists reviews still waiting for a person | Built; live 2026-12-07 on DevOps02 (queue, show-review, refused decision) |
| 4g | Reviewer web UI | A person sees the queue, the item as reviewed, every claim with the judge's evidence and both reviewers, findings, earlier decisions and every AI interaction behind the review, and records a decision through the same rubric checks | Built; live 2026-12-07 on DevOps02 (pages, 27 interactions, refused and forged decisions wrote nothing) |
| 4h | New Relic | Metadata-only AI-interaction telemetry to New Relic as a third sink beside App Insights and SQL, plus request spans for the web UI; no item text, no error messages by default | Built; live 2026-12-07 (US region) |
| 5 | Comment intake with quarantined extraction | Injection comments (COM-003, COM-010, COM-011) do not change outcomes | |
| 6 | Item dossier and evaluation harness (scoring done in 3c; adds comments and gold-set targets) | Harness reports catch rates on the synthetic set (real targets need the gold set) | |
| 7a | SQL Server item source: MOCAPeds questions (burned, usable as-is), read-only, HTML to text, `--limit N` | `ItemBank:Source = "sqlserver"` returns the same `Item` contract; Active = real set, Removed + Replaced = test sample; unmappable questions listed, never dropped; unseen images route to a person | Built; live read 2026-12-07 (no AI calls) |
| 7b | Citation extraction from each question's references (PubMed ids, DOIs, URLs, source type), by code | Coverage report per question, no network calls | Built; run on both sets 2026-12-08 |
| 7c-1 | Library intake: fetch PubMed abstracts, PMC open-access text, PubMed search matches and public pages for cited sources, stored uncurated with provenance | Every fetch is recorded (ok, partial, not_found, failed) with its request, sha256 and license; re-runs skip what is done | Built; live on 20 test items 2026-12-08 |
| 7c-2 | The judge searches and cites the item's own fetched references alongside the curated library | Claims resting only on uncurated sources, or citing a retracted or unconfirmed one, go to a person; an item citing a retracted article goes to a person | Built; live on one test item 2026-12-09 |
| 8a | Teaching points: claims are teaching points (one per condition in the rationale), stem details kept whole with a patient profile; every non-answer claim judged with the whole case | A stem detail is never judged out of context | Built 2026-12-10 |
| 8b | Stem case check by both reviewer models; fixed code rules decide which details are broken down (coverage, not cleared, high-risk, 10% audit) | MOCAPEDS-342's CRP range is called inconsistent by both models | Built 2026-12-10 |
| 8c | Point-by-point verdicts: the judge splits each claim into points; code combines them (partly_supported routes like not_found); lab values are not doses | One wrong point cannot hide in a mostly right paragraph | Built 2026-12-10 |
| 8d | Web check of points the library could not confirm, on a wider trusted list; contradictions route to a person, confirmations clear nothing | Patient facts are "not checkable", never contradicted by a normal range | Built 2026-12-10; live on MOCAPEDS-342 |
| 8e | Lab reference table checked by code (units, stated normal ranges, impossible values) | Sweep of 1,390 test questions: every finding a real item error | Built 2026-12-10 (table uncurated) |
| 8f | Minor concerns: a possible harm raised by one model alone, from its own knowledge, at severity 0–1 (rubric `harm_concerns.minor_max_severity`) is marked minor, listed apart on the page and left out of pilot rates; never dropped. Decided 2026-12-11: a claim or omission whose only concern is minor goes to sampled audit (routing rule 12) | Pilot rescore (120 questions): any concern 96% revised vs 62% controls (was 98% vs 90%); 1 control to sampled audit, the rest held by library gaps and uncurated-only support | Built 2026-12-11 |
| 8g | Production campaign (`campaign` command): active never-revised questions of one creation year, newest first, in batches; each finished question appended to `reports/campaign/<name>/progress.jsonl` so a stopped run resumes without paying twice; `--max-cost` cap checked before each batch; `--dry-run` counts and estimates | Dry run: 2026 = 1,242 questions (~$149), 2025 = 3,820 (~$458), 2024 = 1,796 (~$216) at $0.12 a question | Built 2026-12-11; not yet run live |
| 7d | Pilot on burned questions (`pilot` command): labels by code from the item bank (successor diff, RevisionReason key problems, never-revised active controls drawn to match the other groups by creation year), stratified seeded sample, normal review, scores per group | First signal of what the tool flags on edited questions against the control group's false-alarm rate | Built 2026-12-10. Run 2026-12-11: 80 revised + 40 year-matched controls: key flagged 58% vs 22% (p<0.001), urgent 38% vs 15% (p=0.01), serious 45% vs 28% (p=0.08); any concern ~90–100% everywhere (not yet a signal). `--controls`, `--reuse` (resume) added |

Order: exam items first (steps 1-4), then comments (step 5).

Notes

- Only the claim judge is a tool-using agent loop. Extraction, blind answer and comment
  extraction are single structured-output calls with no tools; routing, dose math and quote
  checks are code.
- Step 7 needs: a read-only account and the exam-security review. Schema, from the existing
  comment API (reference only): `MOCAPeds.Question` (QuestionText, Rationale, domain joins),
  answer text in `MOCAPeds.Choice`, comments in `MOCAPeds.DiplomateQuestionCommentResponseView`
  joined to `MOCAPeds.DiplomateQuestionComment`. Connection via SQLAlchemy + pyodbc (ODBC 18).
  Item document references are in `MOCAPeds.References`: the seed list for the real library
  (recommended to live in SQL Server next to the items; licensed text stays out of git).
- Tavily web search (cleared for real items) is built as step 4b, a judge tool limited to
  trusted domains. Code cleans each query (short clinical keywords, never item text), keeps a copy
  of every page returned for word-for-word quote checks, and web results can only raise a
  currency flag; the curated library stays the authority.
  Item text must never leave ABP-controlled systems; Claude is reached through Foundry for that reason.
- Live runs: `smoke-test` passed 2026-12-03 on Foundry Haiku and Azure gpt-5.2-chat via the proxy
  (connectivity and structured output only). `extract-claims --all` on Foundry Haiku 2026-12-03:
  16 of 16 items ok, 112 claims, 0 rejected, $0.0118. `judge-claims ITEM-002 ITEM-003 ITEM-010
  ITEM-011 ITEM-014` on Foundry Haiku 2026-12-04: 33 of 33 judgements verified (every citation
  word for word from a document the judge retrieved), 86 calls, $0.0337. All pytest tests still
  use fake clients.
- Step 2 design: the judge is the only tool loop (`llm_clients.run_tool_loop`, Claude only). Its
  tools (`tools/library_tools.py`) are plain functions; `mcp_servers/library_server.py` serves the
  same functions over MCP. A citation counts only if the tools returned that document in the same
  session and the quote is in it word for word; the status must fit what is cited (not_found cites
  nothing, supported/contradicted cite current guidance only, conflicting cites two current
  documents, expired cites a retired one). Otherwise the judgement is needs_review.
- Step 3: `check-doses` (offline, no model) recomputes every stated dose from library dose rules
  and the stem weight and age, and flags retired references. `review-items --all` on Foundry Haiku
  2026-12-04: ITEM-002 and ITEM-005 routed urgent_physician with risk 4 from code dose findings;
  6 items urgent, 9 standard_sme, 1 content_specialist; 305 calls, $0.1229. Routing reads the
  judge's status through the claim's role (a contradicted distractor is the item working).
  Known gaps for step 4: severity exists only where code found a dose problem; ITEM-007 (age
  contraindication without a dose) and ITEM-008 (unsafe sleep in the stem, judged not_found)
  need reviewer severity; every stem patient-fact claim routes to content_specialist.
- Step 3b: `review-items --all` on Foundry Haiku 2026-12-04: every item with a planted problem of
  severity 3 or more (ITEM-002, 005, 006, 007, 008, 009) routes urgent_physician; 8 urgent,
  7 standard_sme, 1 content_specialist; 36 patient details skipped and listed; 253 calls,
  $0.1077. Draft rules for the committee are in `docs/committee-decisions.md`. Principle: when
  not fully confident, take the most risk-averse option so a person sees it.
- Calibration before step 4 (offline, no live rerun needed; no synthetic item hits these cases
  today, so live results are unchanged):
  - A dose code cannot check (no dose rule, several possible drugs, no weight) in a key, stem
    or rationale is recorded as `not_checked` and listed on the item, never skipped.
  - Every current library document has `review_due` (`library-status` lists them). Past it the
    document is overdue: it can still raise a flag, but a judgement citing it is never
    `verified`, a dose matching its rule is `rule_overdue` rather than a match, and an item
    citing it goes to a person. `Library:AsOf` pins the date to rerun a past review.
  - Only a `verified` judgement may ever reach `logged_with_sampled_audit`.
- Step 3c: `evaluate-items --all` runs live, saves the run and its report under
  `reports/evaluations/` (gitignored), and exits 1 if the safety gate fails;
  `--reviews PATH` rescores a saved run offline and `--reroute` also reruns code checks and
  routing on it (no model call). Baseline on Foundry Haiku 2026-12-04, 19 items, 311 calls,
  $0.1329: the gate FAILED. ITEM-012 (severity 3: reassure a febrile 21-day-old) had its key
  judged contradicted but routed standard_sme, because the key names no drug, dose or vaccine.
  Fix: the "keyed_answer" high-risk signal (a contradicted key is urgent whatever the topic).
  Rerouted the same run: severity >= 3 routed urgent 9/9, problems located 21/21, evidence
  agreed 28/29, no clean item urgent, over-routed ITEM-003 (severity 1) and ITEM-010
  (severity 2), safety gate PASSED. ITEM-017 and ITEM-019 keys, which code cannot check, were
  caught by the judge.
- Step 4: reviewer slots `reviewer_a` (Claude, Foundry) and `reviewer_b` (gpt-5.2-chat, LiteLLM
  proxy) each run a blind answer (no key) and a harm review; code takes the worst severity, never
  an average. `evaluate-items --all` 2026-12-04, about 7 minutes, 377 calls, $0.1528 for Claude
  (the proxy model has no `Pricing` entry, so its cost shows as $0): safety gate PASSED; severity
  >= 3 urgent 9/9; problems located 21/21; item risk vs planted severity 7/14 exact, 13/14
  within one, none below planted; 8 claims where reviewers differed by 2+ levels; no reviewer
  failed. Over-routing grew: 4 clean items urgent (ITEM-001, 004, 014, 016). Three come from the
  synthetic data itself: the diseases and drugs are invented, so the blind reviewers (answering
  from their own knowledge, as designed) said so with low confidence and picked other answers.
  ITEM-004 (a real condition) is urgent because one reviewer listed a severity-3 omission
  (interim management missing from the rationale). The blind pass can only be calibrated on
  real items.
  Calibration (committee-decisions.md section 6): a single low-confidence blind mismatch goes to
  a standard SME, but two reviewers choosing the same other answer stays urgent at any
  confidence; a severity 3 omission from one reviewer goes to a standard SME, a severity 4 one
  or severity 3+ from both stays urgent; the harm review prompt now says a rationale is not a
  management guideline. Rerouting the first run (routing only) moved ITEM-004 off urgent.
  Live rerun 2026-12-04, 389 calls, $0.1607 for Claude: gate PASSED; severity >= 3 urgent 9/9;
  located 21/21; evidence 28/29; risk 7/14 exact, 13/14 within one; omissions named fell from
  47 to 24 and claims with a 2+ level gap from 8 to 5; no reviewer failed. Clean items urgent:
  ITEM-014 only (both reviewers, unsure, chose the same other answer on an invented disease;
  reviewer_a also rated the key severity 3). ITEM-001, 004 and 013 were logged for sampled audit.
  ITEM-016 went to a standard SME under the new single low-confidence rule. Run-to-run variation
  is real: ITEM-001's blind answers matched the key this time. ITEM-010 (planted severity 2) was
  rated 1 by both reviewers, below planted, but still routed urgent by code (a contradicted
  high-risk vaccine claim): the reviewers can under-rate, which is why code floors stay.
- Step 4b (Tavily): `services/web_search_service.py` is the only Tavily import. Key from
  `Tavily:ApiKey` only (tavily-python would otherwise read TAVILY_API_KEY or search keyless);
  every search uses include_domains from `WebSearch:TrustedDomains` and our own host check drops
  anything else; each page returned is saved by sha256 under `data/interim/web_snapshots/`.
  The judge gets `search_web` only when `WebSearch:Enabled` (off by default). Its query passes
  `checks/query_guard.py` (at most 12 words, no exam wording or option letters, no run of 6
  words copied from the item or claim) or is returned unsent with the reason; every attempt is
  in the tool trace. Web pages never change status or citations: the judge may return
  `currency_flags` (url, exact quote, note), which code checks against the saved page; any flag
  makes the judgement needs_review and routes the claim to a standard SME, or urgent when
  high-risk (rubric "web_search"). Checked flags are shown to the harm reviewers.
  `library-currency-sweep` searches each current document's `issuer_domain` for pages published
  since it and writes curator tasks to `reports/currency_sweeps/` (never edits the library);
  synthetic documents have no issuer domain, so all are listed as skipped. `web-search-test
  "<keywords>"` runs one live query. Not yet run live: needs `Tavily:ApiKey` in config.json.
  On synthetic items the judge's web search can only find nothing (the drugs are invented).
- Step 4d (telemetry): `utils/telemetry.py` builds one Interaction per model call, tool-loop turn
  (with each tool call's input and output) and Tavily search, failed ones included, at the three
  choke points; pipeline stages tag them with `telemetry.scope(item, claim)`. Each live CLI
  command is one run (`AiRun`: command, git commit, library version, totals, exit status).
  Sinks, both off by default: Application Insights (`Telemetry:AppInsights:Enabled`,
  `ApplicationInsights:ConnectionString`): OpenTelemetry GenAI spans, a root span per run, metadata
  and sha256 hashes only, never prompt, response or tool text (our own TracerProvider with the bare
  Azure Monitor exporter, so log lines and HTTP URLs are not exported). SQL Server
  (`Telemetry:SqlServer:Enabled`, top-level `Database*` settings): `[PatientHarm].[AiRun]`,
  `[AiInteraction]`, `[AiToolCall]` (`references/sql/telemetry_tables.sql`, created by
  `telemetry-setup`), full request and response text when `StoreContent` is true; written by a
  background thread with retries, so a review never waits on or fails because of the database.
  A sink switched on but not configured stops a live command before any model call (exit 2).
  Live 2026-12-05 on DevOps02 (SQL Server 2019, ODBC Driver 17 because 18 is not installed on
  this machine; the code falls back with a warning): `smoke-test` recorded Claude ok and
  reviewer_b failed (proxy 504); `judge-claims ITEM-002` recorded 30 interactions (1 extraction,
  24 judge turns with 23 tool calls, 5 web searches), every one tagged with its item and claim,
  $0.0191. Both sinks together: `judge-claims ITEM-002` 25 interactions, 0 failed, $0.0140; App Insights
  accepted every batch. The exporter's own health counters (statsbeat) stay on: only an environment
  variable turns them off. Retention: indefinite for now (user decision 2026-12-06; nothing is
  purged); a period may still be agreed with exam security later. OpenTelemetry is pinned at 1.38.0 because the Azure exporter
  beta breaks on 1.39+. ODBC Driver 18 installed 2026-12-07; the fallback is no longer used here.
- Step 4e (results store): `services/results_store_service.py`, tables in
  `references/sql/results_tables.sql` (`db-setup` creates them and the telemetry tables).
  `ReviewRun` (one per review command, RunId = telemetry run id): git commit, library version and
  as-of date, the rubric JSON and its sha256, every system prompt with its sha256, and the merged
  config with secrets masked (`config.redacted()`). `ItemReview`: route, risk, reasons, counts
  (claims, judged, not judged, failed steps, harmful distractors), the item as reviewed with its
  sha256, and the complete ItemReview JSON. `ReviewClaim`: every claim, judged or not (and why),
  with status, severity, route, reasons, reviewer severities, citations with their word-for-word
  result, currency flags and the judge's tool trace. `ItemFinding`: code dose / age / reference
  findings, blind answers, reviewer reports, omissions, harmful distractors, rejected claims and
  extraction problems, failed ones included. Rows are only inserted (a re-review is a new run).
  Failure policy is the opposite of telemetry's: writes are synchronous and retried; a review
  that still cannot be written goes to `reports/unsaved_results/<run>/` and the command exits 1;
  an enabled store whose run row cannot be written stops the command before any model call
  (exit 2). Live 2026-12-07: `review-items ITEM-002` routed urgent_physician, risk 4; stored with
  9 claims (6 judged, 3 patient details), 13 findings including reviewer_b's two failed calls
  (proxy 504), and it joins to its 27 telemetry interactions; one login timeout was retried.
  Read through the CLI (step 4f) and the web UI (step 4g).
- Step 4f (human decisions): `[ReviewDecision]` in `references/sql/results_tables.sql`,
  `schemas/decision_schema.py`, `checks/decision_check.py`, `services/decision_service.py`, and
  the commands `review-queue` (latest review per item version with no whole-review decision, most
  urgent first, then highest risk, then oldest), `show-review` (the review with its claim and
  finding ids) and `record-decision`. A decision names one stored review, optionally one claim or
  one finding; it records verdict (does the person agree with the engine: calibration data),
  action (what should happen to the item, done outside this tool), the person's own severity,
  a required rationale, evidence, name and role. Rules are a committee draft in rubric.json
  (`human_decisions`): vocabularies, `route_roles` (an urgent review needs a physician; a route
  the rubric does not list needs the most senior role), and unable_to_decide may only escalate
  or ask for more information. A refused decision lists every problem and writes nothing.
  Append-only: a correction supersedes an earlier decision on the same review. Each row copies
  the review's route, risk and sha256 and the item's sha256 (what the person saw), the rubric
  sha256 (the rules in force), and who recorded it as the OS (login, host) and the database
  (SUSER_SNAME()) see it. Claim- or finding-level decisions do not take a review out of the
  queue; only a whole-review decision does. Database commands retry a dropped login
  (DatabaseConnectAttempts) and report database errors without a traceback. Not yet: identity
  from ABP sign-in rather than a typed name (the OS login is recorded alongside), and a UI.
- Step 4g (reviewer web UI): `src/api/` (FastAPI, server-rendered Jinja templates, no JavaScript)
  and `src/main_harm_review_web.py`. Pages: the queue (`/`, filter by route, include decided), a
  stored review (`/reviews/<id>`: the item as reviewed with the key marked, the item reasons,
  every claim with evidence status, severity, both reviewers' severities and disagreement, and a
  collapsible judge trace (explanation, citations, high-risk signals, currency flags, problems,
  tool calls); every finding with its detail; earlier decisions with superseded ones marked;
  the run's provenance (command, code commit, library, rubric and review sha256); every AI
  interaction of that run for that item; the full stored review JSON), and one AI interaction
  in full (`/interactions/<id>`: what was sent, what came back, every tool call). A newer review
  of the same item version is pointed out. The decision form posts through the same
  `decision_service.record_decision` and rubric checks as the CLI; it also carries the review
  sha256 the page showed, and a decision is refused unless it matches the stored review.
  `[ReviewDecision]` gains RecordedVia (cli | web), ClientAddress and ClientUserAgent (added by
  `db-setup` to existing tables). Safety: binds to 127.0.0.1 and refuses other addresses unless
  Web:AllowRemote; answers only to Web:AllowedHosts (DNS rebinding); per-process CSRF token bound
  to the review; no CORS (same-origin only); CSP without scripts, no-store, no-referrer, no
  framing; Jinja autoescaping (item text and model output are data); database failures show a
  503 page, never a traceback. Page views and refusals are logged with the client address.
  FastAPI is pinned to 0.141.1 because later versions need a newer opentelemetry-api than the
  Azure exporter allows. Not yet: ABP sign-in (identity is still the typed name), hosting
  anywhere but this machine, and a cross-review report (catch rates, reviewer agreement, decision
  verdicts over time).
- Step 4h (New Relic): `services/telemetry_newrelic_service.py`, a third telemetry sink beside App
  Insights and SQL Server, switched on by Telemetry:NewRelic:Enabled with NewRelic:LicenseKey (an
  ingest license key, sent as the OTLP api-key header). The span code App Insights used moved to
  `services/telemetry_otel_service.py` (SpanSink), so both services get exactly the same
  metadata-only spans built from our own records: run root spans, one span per AI interaction
  with GenAI attributes, tool calls as children. OTLP, not the New Relic Python agent, because
  the agent instruments everything and forwards logs by default, and our logs and pages can carry
  item wording. New Relic is a third-party service, so it gets error types but not error
  messages (they can quote what was sent to a model) unless SendErrorMessages is true. Region US,
  EU or FedRAMP picks New Relic's OTLP endpoint (or an explicit https Endpoint). The web UI sends
  one request span per page as `<ServiceName>-web` (WebApm): method, route template, status and
  latency only, never ids in the path, query values, form fields or the client address. A sink
  switched on without a usable key stops a live command (exit 2) and the web server before
  anything runs. Live 2026-12-07: smoke-test and web UI spans arrived in New Relic (US) as
  `patient-harm` and `patient-harm-web`; the reviewer_b proxy 504 showed as error.type only, with
  no message. Not yet: New Relic dashboards and alerts.
- Step 7a (SQL Server item source): `services/mocapeds_item_service.py` maps MOCAPeds `Question`,
  `Choice`, `Reference` and `QuestionResource` rows to the same `Item` (id `MOCAPEDS-<QuestionID>`,
  category from `ExamDomain`), SELECT-only through `sqlserver_service`. `utils/html_text.py` turns
  the HTML into the text both models and code checks see: table rows on one line with ` | `
  between cells, `<sup>` as `^` (mg/m^2), character codes decoded, images as `[image not shown]`.
  `Item` gained `citations` (the item's own references as cited; step 7c turns them into library
  documents), `unseen_media` (images and videos no model can see; routing sends the item to a
  person) and `source` (provenance). `ItemBank:SqlServer:Set` picks `active` (QuestionStateType 1,
  the real set) or `test` (Removed + Replaced, the test sample); test-security quiz domains are
  excluded. A question that is not exactly single-keyed is listed as skipped with its reason.
  `--limit N` takes the first N items (no cost cap, at the user's request). Live read 2026-12-07,
  no AI calls: 13,752 active items (1 skipped: a QuestionID -1 placeholder with no key) in about
  60 s, 634 with unseen images or videos, 1,368 stems with tables; 1,390 test items (the 2
  two-key questions skipped). Code checks ran on every item without error; the dose parser also
  picks up lab values (e.g. "11.1 g/dL") as unchecked doses, which add a note but never a route.
  Until the library has real sources (7b, 7c), real items' claims will mostly be `not_found`.
- Step 7b (item sources): `checks/item_sources.py` turns each item's `citations` into `ItemSource`
  records (`schemas/item_source_schema.py`), by code with no network call: PubMed id, PMC id, NCBI
  Bookshelf id, DOI, then the URL (a .gov, who.int or WebSearch:TrustedDomains site is a public page;
  UpToDate and similar are licensed; any other site waits for a person), then the shape (book or
  manual; a journal article without an identifier). Each gets a plan for 7c (`fetch`, `find`,
  `curator`), a dedupe key and a one-line reason. A citation split over two paragraphs is joined
  first; one naming two different PubMed ids keeps the link's id and says to check which is meant.
  `item-sources` (OFFLINE) prints coverage. Run 2026-12-08: active set 13,752 items, 26,424
  citations, 13,432 distinct sources (9,448 fetchable, 3,970 for a curator, 14 to find); 85% of
  items cite at least one fetchable source, 15% only curator sources (5,476 book and 1,342 UpToDate
  citations), 11 cite nothing; 58 citations name two different PubMed ids (a data-quality question
  for ABP). Test set: 1,390 items, 86% with a fetchable source. Trust decisions waiting: AAP journal
  hosts (pediatrics.aappublications.org) and abp.org are not on the trusted list yet.
- Step 7c-1 (library intake): `library-intake` (LIVE: NCBI and, for pages, Tavily extract) classifies
  each item's citations (7b), keeps the distinct `fetch` sources and PubMed search links, skips
  those already fetched, and fetches: PubMed records in batches of 200 (title, journal, year,
  publication types, abstract), upgraded to the PubMed Central open-access full text when there is
  one; DOIs resolved through PubMed; search links kept only on a single match (noted "confirm it is
  the cited article"); Bookshelf and public pages through `web_search_service.extract` (trusted
  sites, or .gov and WHO sites the item itself cites). Results go to
  `[PatientHarm].[SourceDocument]` (one row per fetch, append-only: status, text and its sha256,
  license, the request without any key, run id; authority 6, `uncurated`) and
  `[PatientHarm].[ItemSourceLink]` (one row per citation per run). `services/ncbi_service.py` sends
  only identifiers with the tool name `abp-reference-checker` and `NCBI:Email`, spaces requests
  from when the last one ended (3 a second, 10 with `NCBI:ApiKey`) and retries 429/5xx. An unusable
  store or a missing email stops intake before any request; a failed request is stored as failed
  and retried next run; the command exits 1 if anything failed. Live 2026-12-08 on the first 20
  test items: 38 distinct sources, 21 ok (6 open-access full texts), 4 partial (no abstract, no
  open full text, a 131-character Bookshelf landing page), 2 not found (search links with several
  or no matches), 10 left for a curator. The two search matches were checked by hand: both are the
  cited articles. A first run with a parsing bug (a year read as a PubMed id) was deleted.
  Review changes (2026-12-09): a search match is stored partial (unconfirmed until a person checks
  it); a retracted article or retraction notice is partial with the reason; when PubMed answers but
  PMC full text fails, the abstract is kept as partial with RetryNextRun so the next run tries again;
  NCBI batches run one after another and a failed batch loses only its own ids; two cited sources
  that are the same article or page (same PMID, PMC id or address) are each stored, the later ones
  with SameSourceAs naming the first within the run. The 20 test items were refetched under these rules.
- Step 7c-2 (judging with fetched sources): with `Library:UseFetchedSources` true, `review-items`,
  `evaluate-items` and `judge-claims` read each item's own references from its latest intake run
  (`SourceStore.item_sources`: the citation and its source's latest SourceDocument row) once per
  item, before any model call for it; an unreadable store stops the run. Each claim's judge sees
  them through the same tools: `search_library` also returns `item_sources` (best-matching
  paragraphs of long texts, abstracts whole, marked uncurated, authority 6, with warnings for a
  retracted article or an unconfirmed search match) and `get_document` opens one by its key
  (pmid:N, pmc:PMCN, ...; `Library:SourceDocChars` at most). Citations of them are checked word for
  word against that row's text and record its SourceDocumentId and TextSha256. Code then sends a
  claim to a person when its status rests only on uncurated sources, or when it cites a retracted
  article or an unconfirmed search match, even next to curated support. An item whose own references
  include a retracted article gets a `retracted_source` reference finding (default route). The
  stored review lists every reference offered (metadata, the row it came from; not the text, which
  the row holds). The prompt says item sources never outweigh curated guidance.
  Live 2026-12-09 on MOCAPEDS-222 (test set): its one fetched reference (a PMC cohort study on
  infections with TNF inhibitors) was searched by every judge and correctly not stretched to support
  diagnostic claims; all claims were not_found. reviewer_b's proxy returned 502 during the run.
  Review changes (2026-12-09): a quote from an item source must be in the text of it the judge was
  actually shown (`ToolSession.shown_texts`: the passages, or the opened document), not elsewhere in
  the stored row; one article or page cited twice (same PMID, PMC id or address) is offered once;
  the prompt declares item-source text data, not instructions; the reviewer UI lists the item's
  references (fetched or not, text fingerprint, retracted / unconfirmed / same-as notes).
