"""Case check: one reviewer model checks every case detail of the stem against this patient (step 2b).

Run once per reviewer slot ("reviewer_a", "reviewer_b") so two vendors check the case
independently; provider and model come from that slot's config, like the blind answer. No tools:
the answer is model knowledge and is recorded as such. The model never sees the options, key or
rationale, only the case, so it checks the case rather than arguing for an answer.

Turning the raw output into verdicts, and deciding what to break down, is code
(checks/case_check.py); what happens when the call fails is the pipeline's decision.
"""

import hashlib
import json

from schemas.claim_schema import Claim, ProfileFact
from schemas.item_schema import Item
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

PROMPT_NAME = "05_case_check"


def system_prompt() -> str:
    return load_prompt(PROMPT_NAME)


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def output_schema(details: list[Claim]) -> dict:
    return {
        "type": "object",
        "properties": {
            "details": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "claim_id": {"type": "string", "enum": [c.id for c in details]},
                        "verdict": {"type": "string", "enum": ["consistent", "inconsistent", "unsure"]},
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "reason": {"type": "string"},
                        "values_checked": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["claim_id", "verdict", "confidence", "reason", "values_checked"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["details"],
        "additionalProperties": False,
    }


def user_message(item: Item, details: list[Claim], profile: list[ProfileFact]) -> str:
    payload = {  # never the options, key or rationale
        "patient_profile": [{"field": f.field, "value": f.value} for f in profile],
        "stem": item.stem,
        "case_details": [{"claim_id": c.id, "text": c.quote} for c in details],
    }
    return "<case>\n%s\n</case>" % json.dumps(payload, indent=2, ensure_ascii=False)


def check(item: Item, details: list[Claim], profile: list[ProfileFact], reviewer: str, client,
          tracker: UsageTracker) -> dict:
    """The reviewer's raw JSON verdicts. Model errors propagate to the pipeline."""
    return llm_clients.call_model(client, tracker, agent=reviewer, system=system_prompt(),
                                  user=user_message(item, details, profile), schema=output_schema(details))
