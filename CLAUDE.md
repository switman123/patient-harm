# patient-harm

Prototype of a clinical harm review engine for exam items and candidate comments.
Plan: `docs/Patient Harm Review for Exam Items and Candidate Comments Plan.docx` (local only, gitignored).
Build steps: `docs/build-plan.md`. Layout: `docs/PROJECT_STRUCTURE.md`.
`C:\development\CCAF-Prep\research-ops` is reference only. Never change it.

Follows the global ABP standard (CCDS v2), **Anthropic SDK variant (no LangGraph)**.

## Hard rules
- AI flags and people decide. Nothing edits or approves content.
- No real exam items or candidate comments in this repo. Synthetic data only.
- Reviewer models never see raw comment text. Only the quarantined extraction step does,
  and it has no tools and no access to items.
- Every evidence status except `not_found` must cite a library passage, verified word for word by code.
- Never label content "safe". Say "no unresolved findings against library version X on date Y".
- Risk is the worst claim's severity, not a sum.
- Dose and unit math is done by code (`src/checks/`), never by a model. So are lab units and stated
  normal ranges (`checks/lab_check.py` against `data/raw/lab_reference.json`, a draft table awaiting curation).
- The model that drafts a revision never judges it.
- Model API clients live only in `src/utils/llm_clients.py` (with `litellm_client.py` behind it).
  Agents call `call_model`; they never import a provider SDK.
- Tool errors are structured: `{isError, isRetryable, errorCategory, message}`. No silent failures.
  A failed or refused model call routes the claim to a person; it is never "no finding".
- Every agent gets an explicitly scoped tool list.
- Ground truth (`expected_findings.json`) is read only by evaluation code, never by a reviewer.

## Conventions
- Python 3.12, conda env `patient-harm` (`conda env create -f environment.yml`). No venv, no `.env`.
- Tests: `scripts\run_tests.ps1`. Offline only; fake clients; no live API calls unless marked.
- All config via `src/utils/config_loader.py` (`configs/config.json`, never committed). No `os.environ`
  except `CONFIG_DIR`.
- Imports are rooted at `src/`: `from utils.config_loader import config`, never `from src...`.
- Rubric values and routing live in `configs/rubric.json`. They are drafts awaiting committee decisions.
- Claude runs on Microsoft Foundry (`LLM:Provider = "Foundry-Anthropic"`); default model Haiku
  (`AnthropicModel`), overridden per agent by config, never in code.
- The second reviewer is a non-Claude model behind ABP's LiteLLM proxy via `abp-ai-client`, currently
  Azure `gpt-5.2-chat` (`AgentProviders:reviewer_b = "LiteLLM"`, `AgentModels:reviewer_b`; an Ollama
  model on the proxy is a config swap). Only `utils/litellm_client.py` imports `abp_ai_client`,
  and it passes our `config` in with `set_config`. Agents never import it. A proxy call's cost is the
  proxy's own `x-litellm-response-cost`, and its served model is the Azure deployment that answered
  (the requested model is the proxy's group name). With neither a reported cost nor `Pricing:<model>`,
  the cost is recorded as unknown (NULL), never $0.
- Tavily web search: only `services/web_search_service.py` imports `tavily`; key from `Tavily:ApiKey`
  only, every search restricted to `WebSearch:TrustedDomains`. Web pages can only raise currency
  flags, or (the step 3 web check of points the library could not confirm) contradictions that
  route to a person; a web page never changes a status or clears a claim. The curated library stays the authority. Queries pass
  `checks/query_guard.py`: keywords only, never item wording.
- Telemetry: every AI interaction is emitted from `llm_clients` and `web_search_service` via
  `utils/telemetry.py`, never from agents. App Insights and New Relic get the same metadata-only
  spans (`services/telemetry_otel_service.py`; New Relic over OTLP, never its agent, and without
  error messages by default), never item text; the full record goes to SQL Server in the `[PatientHarm]` schema of the shared DevOps02 database. That schema holds only this project's tables (setup refuses a schema with anyone else's). Telemetry failures never stop a review.
- Results store (`services/results_store_service.py`): every item review is stored whole with the
  rubric, prompts and config (secrets masked) in force, under the telemetry run id. Capture as much
  as possible: each AI decision must be reconstructable and defensible. A review that cannot be
  stored is kept as a file and the command exits non-zero; an unwritable store stops a review
  command before any model call. Only `services/sqlserver_service.py` opens SQL Server connections.
- Human decisions (`services/decision_service.py`, `checks/decision_check.py`): people record
  decisions on stored reviews; the tool never acts on them. Rules (who may decide which route,
  vocabularies) are in rubric.json `human_decisions`. Append-only; corrections supersede.
- Reviewer web UI (`src/api/`, `python src/main_harm_review_web.py`): shows the stored record and
  records decisions through `decision_service` only; no JavaScript, no CORS, binds to 127.0.0.1
  until ABP sign-in. FastAPI stays at 0.141.1 while the Azure exporter pins opentelemetry 1.38.
- Library intake (`pipelines/pipeline_library_intake.py`): only `services/ncbi_service.py` calls NCBI
  E-utilities (tool `abp-reference-checker`, contact and optional key from `NCBI:*`), sending identifiers
  only, never item text. Fetched sources are stored uncurated (authority 6) in `[PatientHarm].[SourceDocument]`;
  a claim resting only on uncurated sources goes to a person. With `Library:UseFetchedSources` the judge
  sees an item's own fetched references (step 7c-2), checked word for word like library documents.
- Items come from `services/item_bank_service.py` (`ItemBank:Source`: `json` synthetic, or `sqlserver` =
  MOCAPeds via `services/mocapeds_item_service.py`, read-only). MOCAPeds questions are burned, so they may be
  reviewed as-is, but real item text still never goes into the repo; tests use invented rows.
  `ItemBank:SqlServer:Set`: `active` (real set) or `test` (Removed + Replaced, the test sample).
  The synthetic library (`"synthetic": true`) never judges real items: a review with `ItemBank:Source`
  `sqlserver` refuses it before any model call. `Library:Path` `""` means no curated library yet.
- Claude writes the code and explains each step. Stop after each step for review.
