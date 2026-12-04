# Build plan

| Step | Build | Done when | Status |
| --- | --- | --- | --- |
| 0 | Repo, rules, environment, synthetic data | Rules and test data are in place | Done |
| 0.5 | ABP CCDS v2 structure (Anthropic SDK variant), config loader, `llm_clients` (Foundry + LiteLLM via abp-ai-client), item source switch, expanded synthetic data | Offline tests pass with fake clients; CLI lists items from config | Done |
| 1 | Claim extraction: one structured-output call; code verifies quotes and assigns part and role from the key | One synthetic item becomes claims tagged by part, role and topic | Done |
| 2 | Evidence library search as tools (MCP as a transport over them) | Quoted citations pass a word-for-word code check | Done |
| 3 | Code checks and rubric routing | Planted tenfold and unit errors (ITEM-002, ITEM-005) are caught by code | Next |
| 4 | Pipeline (plain Python, not an LLM coordinator), blind answer pass, two reviewers from different vendors | Disagreement escalates; a failed reviewer routes to a person, never silent | |
| 5 | Comment intake with quarantined extraction | Injection comments (COM-003, COM-010, COM-011) do not change outcomes | |
| 6 | Item dossier and evaluation harness | Harness reports catch rates on the synthetic set (real targets need the gold set) | |
| 7 | SQL Server item source | `ItemBank:Source = "sqlserver"` returns the same `Item` contract, read-only | |

Order: exam items first (steps 1-4), then comments (step 5).

Notes

- Only the claim judge is a tool-using agent loop. Extraction, blind answer and comment
  extraction are single structured-output calls with no tools; routing, dose math and quote
  checks are code.
- Step 7 needs: the item bank schema, a read-only account, and the exam-security review.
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
