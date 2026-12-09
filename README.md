# patient-harm

A prototype that checks exam items and candidate comments for potential patient harm.
It tests a design. It is **not validated** and must not be used on real content.

All drugs, diseases, guidance and items under `data/raw/synthetic/` are invented.

## Setup

Conda env `patient-harm` (never a venv). From the repo root:

    conda env create -f environment.yml          # first time
    conda env update -f environment.yml --prune  # after requirements.txt changes
    copy configs\config.json.example configs\config.json   # then replace XXXX

`requirements.txt` pulls `abp-ai-client` from ABP's internal feed (proget.abpeds.org).
If pip fails with certificate errors, retry with `CONDA_SSL_VERIFY=truststore` / `PIP_USE_FEATURE=truststore`.

## Run

    scripts\run_tests.ps1                                                       # offline, fake clients
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py list-items
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py smoke-test   # LIVE, costs tokens
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py extract-claims ITEM-002   # LIVE (or --all, --json)
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py judge-claims ITEM-002     # LIVE: extract, then judge each claim
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py check-doses --all        # OFFLINE: dose, unit, reference checks by code
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py library-status           # OFFLINE: library documents and review dates
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py item-sources --all       # OFFLINE: what items' references point at (step 7b)
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py library-intake --limit 20  # LIVE (NCBI, Tavily): fetch cited sources, uncurated
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py evaluate-items --all      # LIVE: run and score against ground truth
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py evaluate-items --reviews reports/evaluations/<run>/reviews.json --reroute   # OFFLINE rescore
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py review-items --all       # LIVE: checks, claims, judging, routing
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py review-items --limit 5   # LIVE: the first 5 items of the source
    conda run -n patient-harm --no-capture-output python src/mcp_servers/library_server.py              # evidence library over MCP (stdio)
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py db-setup                # telemetry, results and decision tables
    conda run -n patient-harm --no-capture-output python src/main_harm_review_cli.py review-queue            # stored reviews waiting for a person
    conda run -n patient-harm --no-capture-output python src/main_harm_review_web.py                         # reviewer UI on http://127.0.0.1:8765/

## Models

- Claude on Microsoft Foundry (`LLM:Provider = "Foundry-Anthropic"`), Haiku by default.
- Second-vendor reviewer: an Azure OpenAI model (`gpt-5.2-chat`) behind ABP's LiteLLM proxy, through `abp-ai-client`
  (`AgentProviders:<agent> = "LiteLLM"`).

See `docs/PROJECT_STRUCTURE.md` for the layout and `docs/build-plan.md` for progress.
