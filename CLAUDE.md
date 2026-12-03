# patient-harm

Prototype of a clinical harm review engine for exam items and candidate comments.
Plan: `docs/plan.md` (local only, not committed). Build steps: `docs/build-plan.md`.
`C:\development\CCAF-Prep\research-ops` is reference only. Never change it.

## Hard rules
- AI flags and people decide. Nothing edits or approves content.
- No real exam items or candidate comments in this repo. Synthetic data only.
- Reviewer models never see raw comment text. Only the quarantined extraction step does,
  and it has no tools and no access to items.
- Every evidence status except `not_found` must cite a library passage, verified word for word by code.
- Never label content "safe". Say "no unresolved findings against library version X on date Y".
- Risk is the worst claim's severity, not a sum.
- Dose and unit math is done by code, never by a model.
- The model that drafts a revision never judges it.
- Model API clients live only in `patient_harm/model_client.py`.
- Tool errors are structured: `{isError, isRetryable, errorCategory, message}`. No silent failures.
- Every agent gets an explicitly scoped tool list.

## Conventions
- Python 3.12, conda env `patient-harm`. Tests: `conda run -n patient-harm pytest`.
- Rubric values and routing live in `config/rubric.json`. They are drafts awaiting committee decisions.
- Default model is Haiku, to keep cost low. A local Ollama model is the planned second reviewer.
- Claude writes the code and explains each step. Stop after each step for review.
