# Build plan

| Step | Build | Done when | Status |
| --- | --- | --- | --- |
| 0 | Repo, rules, environment, synthetic data | Rules and test data are in place | Done |
| 0.5 | ABP CCDS v2 structure (Anthropic SDK variant), config loader, `llm_clients` (Foundry + LiteLLM via abp-ai-client), item source switch, expanded synthetic data | Offline tests pass with fake clients; CLI lists items from config | Done |
| 1 | Claim extraction: one structured-output call; code verifies quotes and assigns part and role from the key | One synthetic item becomes claims tagged by part, role and topic | Done |
| 2 | Evidence library search as tools (MCP as a transport over them) | Quoted citations pass a word-for-word code check | Done |
| 3 | Code checks and rubric routing | Planted tenfold and unit errors (ITEM-002, ITEM-005) are caught by code | Done |
| 3b | Age restrictions by code, high-risk signals by code, claim kinds (patient details skipped, with a backstop), committee memo | ITEM-007 and ITEM-008 route urgent; patient details stop reaching content specialists | Done |
| 4 | Pipeline (plain Python, not an LLM coordinator), blind answer pass, two reviewers from different vendors | Disagreement escalates; a failed reviewer routes to a person, never silent | Next |
| 5 | Comment intake with quarantined extraction | Injection comments (COM-003, COM-010, COM-011) do not change outcomes | |
| 6 | Item dossier and evaluation harness | Harness reports catch rates on the synthetic set (real targets need the gold set) | |
| 7 | SQL Server item source | `ItemBank:Source = "sqlserver"` returns the same `Item` contract, read-only | |

Order: exam items first (steps 1-4), then comments (step 5).

Notes

- Only the claim judge is a tool-using agent loop. Extraction, blind answer and comment
  extraction are single structured-output calls with no tools; routing, dose math and quote
  checks are code.
- Step 7 needs: a read-only account and the exam-security review. Schema, from the existing
  comment API (reference only): `MOCAPeds.Question` (QuestionText, Rationale, domain joins),
  answer text in `MOCAPeds.Choice`, comments in `MOCAPeds.DiplomateQuestionCommentResponseView`
  joined to `MOCAPeds.DiplomateQuestionComment`. Connection via SQLAlchemy + pyodbc (ODBC 18).
- Tavily web search (cleared for real items) is planned after step 3 as a judge tool limited to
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
