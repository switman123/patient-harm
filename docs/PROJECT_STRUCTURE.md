# Project structure

CCDS v2 layout, Anthropic SDK variant (no LangGraph). Keep this file in sync with the tree.

```
patient-harm/
├── configs/
│   ├── config.json            real values incl. keys (gitignored, never baked into Docker)
│   ├── config.Dev.json        optional local overlay (gitignored)
│   ├── config.json.example    committed template, XXXX placeholders
│   └── rubric.json            harm rubric and routing (committed; drafts for the content committee)
├── src/                       package root: imports are `from utils...`, never `from src...`
│   ├── main_harm_review_cli.py   CLI entry point; configures logging for the CLI
│   ├── main_harm_review_web.py   reviewer web UI entry point (step 4g); logging, localhost bind
│   ├── api/                   reviewer web UI (FastAPI, server-rendered, no JavaScript):
│   │                          __init__.py (app, host check, security headers), routes.py (pages),
│   │                          models.py (decision form), web.py (templates, filters, CSRF token),
│   │                          templates/*.html, static/app.css
│   ├── agents/                <domain>_agent.py, one role = one module = one prompt
│   │                          claim_extraction_agent.py (step 1), claim_judge_agent.py (step 2),
│   │                          blind_answer_agent.py, harm_reviewer_agent.py (step 4),
│   │                          case_check_agent.py (step 2b: each reviewer model checks the stem case),
│   │                          web_check_agent.py (step 3: unconfirmed points looked up on trusted sites)
│   ├── pipelines/             pipeline_<domain>.py: order of stages and failure policy
│   │                          (pipeline_library_intake.py: fetch what items cite, step 7c;
│   │                          pipeline_pilot.py: label, sample, fetch, review and score, step 7d;
│   │                          pipeline_campaign.py: the production run, one year newest first,
│   │                          batched, resumable from reports/campaign/<name>/progress.jsonl, cost-capped)
│   │                          pipeline_item_review.py (extraction, then judging in parallel),
│   │                          pipeline_library_currency.py (Tavily sweep: curator tasks only)
│   ├── checks/                deterministic rules: dose and unit math, reference status,
│   │                          routing, worst-severity aggregation. Never a model.
│   │                          quote_check.py (word for word), claim_validation.py (step 1),
│   │                          citation_check.py (step 2), dose_check.py, reference_check.py,
│   │                          routing.py (step 3), restriction_check.py, item_text.py (step 3b),
│   │                          lab_check.py (step 4: lab units, stated normal ranges, impossible values),
│   │                          item_sources.py (step 7b: what an item's references point at),
│   │                          reviewer_validation.py (step 4), query_guard.py (what may leave in a
│   │                          web query), distractor_harm.py (wrong options harmful if chosen),
│   │                          decision_check.py (step 4f: who may decide, decision vocabularies),
│   │                          harm_concerns.py (one list per item: where, why, who, evidence strength),
│   │                          case_check.py (step 2b: fixed rules for which stem details are broken down),
│   │                          web_check.py (step 3: which points go to the web; quotes checked on the saved page)
│   ├── evaluation/            item_scoring.py (step 3c): scores a run against planted ground truth;
│   │                          the only code that reads expected_findings.json;
│   │                          pilot.py (step 7d: labels from the item bank, sample, scores; no model)
│   ├── tools/                 tool functions agents may call, structured errors, scoped per agent:
│   │                          library_tools.py (search_library, get_document, ToolSession; the
│   │                          item's fetched references when Library:UseFetchedSources),
│   │                          web_tools.py (search_web: judge and web check, when WebSearch:Enabled)
│   ├── mcp_servers/           MCP transport over tools/ (same functions, no new logic):
│   │                          library_server.py (stdio)
│   ├── schemas/               Pydantic contracts: item, item_source, claim, case_check, judgement, web_check, lab, pilot, review, reviewer, library, comment, evaluation, decision
│   ├── services/              external I/O: item_bank_service (JSON or SQL Server, by config),
│   │                          mocapeds_item_service (MOCAPeds questions -> Item, read-only),
│   │                          ncbi_service (the only NCBI E-utilities caller: PubMed, PMC; ids only),
│   │                          source_store_service (fetched sources and item links, append-only),
│   │                          rubric_service (reads configs/rubric.json), library_service,
│   │                          web_search_service (the only Tavily import; trusted domains, page copies),
│   │                          lab_table_service (reads the lab reference table),
│   │                          telemetry_otel_service (the metadata-only span sink both use),
│   │                          telemetry_appinsights_service (those spans to App Insights),
│   │                          telemetry_newrelic_service (the same spans to New Relic over OTLP,
│   │                          plus the web UI's request spans),
│   │                          telemetry_sql_service (full interaction record, background writer),
│   │                          results_store_service (every item review with its provenance),
│   │                          decision_service (people's decisions on stored reviews; the queue),
│   │                          sqlserver_service (the one place SQL Server connections are opened)
│   ├── prompts/               NN_<agent>.md system prompts: 01_claim_extraction.md, 02_claim_judge.md,
│   │                          03_blind_answer.md, 04_harm_review.md, 04_harm_review_distractor_harm.md, 05_case_check.md,
│   │                          06_web_check.md
│   │                          (appended only with Pipeline:DistractorHarm on)
│   └── utils/
│       ├── config_loader.py   the `config` singleton; the only reader of CONFIG_DIR
│       ├── html_text.py       item bank HTML -> the text models and code checks review (tables, units)
│       ├── llm_clients.py     the ONLY app-facing model entry point; provider per agent
│       ├── litellm_client.py  second-vendor reviewer via abp-ai-client and the LiteLLM proxy
│       ├── llm_errors.py      LLMConfigError, ModelRefusal, ModelOutputError
│       ├── llm_result.py      provider-neutral response shape
│       ├── prompt_loader.py   loads prompts anchored to its own file
│       ├── telemetry.py       one record per AI interaction (model call, tool-loop turn, web search) to every sink
│       └── usage_tracker.py   thread-safe token, latency and cost records
├── tests/                     conftest.py (src/ on sys.path, per-test temp config), fakes.py, test_*.py
├── scripts/run_tests.ps1      the one way to run tests
├── data/
│   ├── raw/lab_reference.json lab normal ranges, units and possible values (draft, uncurated)
│   ├── raw/synthetic/         items, library, comments, expected_findings (all invented)
│   ├── interim/  processed/  external/   (interim/web_snapshots/: saved web pages, gitignored)
├── references/{sql,postman,azure}/  sql/telemetry_tables.sql, sql/results_tables.sql, sql/library_tables.sql (run by db-setup)
│                              azure/patient-harm-telemetry.workbook.json (App Insights workbook, gallery template)
├── docs/                      build-plan.md, PROJECT_STRUCTURE.md, committee-decisions.md (plan .docx is gitignored)
├── notebooks/  reports/figures/  diagrams/  trained_models/  logs/
├── Docker/                    Dockerfile (+ msodbcsql18 for SQL Server) and entrypoint.sh
├── environment.yml            conda env `patient-harm`; installs requirements.txt
└── requirements.txt           the single, pinned dependency list
```

## Layering

- Data contracts live in `schemas/`, external I/O in `services/`, model logic in `agents/`.
- `api/` only renders what `services/decision_service.py` reads and records decisions through it;
  it holds no rules (those are `checks/decision_check.py`) and never calls a model.
- `checks/` is this project's addition to the standard layout: clinical rules that must be code
  (the hard rules forbid a model doing dose math or deciding routes), which are neither I/O nor
  cross-cutting utilities.
- Agents call `utils.llm_clients.call_model` only. Pipelines own order and failure policy;
  a failed reviewer call marks the claim for human review, never "no finding".
- Telemetry is emitted at the choke points (`llm_clients.call_model`, `llm_clients.run_tool_loop`,
  `web_search_service.search`), never by agents. Pipeline stages only set `telemetry.scope(item,
  claim)`. The entry point configures the sinks and makes each live command one run.
- Results store: the entry point opens it for review commands and the pipeline hands each finished
  review to it (`review_items(on_review=...)`); pipelines and agents never write to a database.
  Unlike telemetry, a result that cannot be stored is never silent: kept as a file, non-zero exit.
