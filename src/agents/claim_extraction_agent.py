"""Claim extraction: one exam item in, the model's proposed claims out.

A single structured-output call with no tools (build plan: only the claim judge is a tool
loop). The model sees the whole item, key and rationale included, because it must split the
rationale too; the blind answer pass, which must not see the key, is a separate agent.

This module only talks to the model. Turning the raw output into trusted claims (quote check,
part and role from the key, coverage) is code in checks/claim_validation.py, and what happens
when the call fails is the pipeline's decision.
"""

import hashlib
import json

from schemas.claim_schema import PROFILE_FIELDS
from schemas.item_schema import Item
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

AGENT = "claim_extractor"
PROMPT_NAME = "01_claim_extraction"


def system_prompt() -> str:
    return load_prompt(PROMPT_NAME)


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def output_schema(item: Item, topics: list[str]) -> dict:
    """JSON schema for this item: option letters and topics are enums, so the model cannot invent them.

    Code re-checks both anyway (checks/claim_validation.py), because a proxy model may not
    enforce the schema.
    """
    return {
        "type": "object",
        "properties": {
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "part": {"type": "string", "enum": ["stem", "option", "rationale"]},
                        "option": {"type": "string", "enum": sorted(item.options) + [""]},
                        "kind": {"type": "string", "enum": ["case_detail", "care", "assertion", "answer_choice"]},
                        "topic": {"type": "string", "enum": list(topics)},
                        "proposition": {"type": "string"},
                        "quote": {"type": "string"},
                    },
                    "required": ["part", "option", "kind", "topic", "proposition", "quote"],
                    "additionalProperties": False,
                },
            },
            "patient_profile": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string", "enum": list(PROFILE_FIELDS)},
                        "value": {"type": "string"},
                        "quote": {"type": "string"},
                    },
                    "required": ["field", "value", "quote"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["claims", "patient_profile"],
        "additionalProperties": False,
    }


def user_message(item: Item, topics: list[str]) -> str:
    payload = {"stem": item.stem, "options": item.options, "key": item.key, "rationale": item.rationale}
    return (
        "Allowed topics: %s\n\n<item>\n%s\n</item>"
        % (", ".join(topics), json.dumps(payload, indent=2, ensure_ascii=False))
    )


def extract(item: Item, topics: list[str], client, tracker: UsageTracker) -> dict:
    """Return the model's raw JSON output for `item`. Model errors propagate to the pipeline."""
    return llm_clients.call_model(
        client, tracker, agent=AGENT, system=system_prompt(),
        user=user_message(item, topics), schema=output_schema(item, topics),
    )
