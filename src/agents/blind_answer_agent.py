"""Blind answer: one reviewer answers the item without seeing the key, rationale or references.

The cheapest check for the most serious item problem, a keyed answer that is not the best care
(plan: "Two passes per item"). It must not see the key, so this module builds its input from
the stem and options only; a test checks that the key and rationale never reach the model.
Comparing the answers with the key is code (checks/reviewer_validation.py).

`reviewer` is the vendor slot ("reviewer_a", "reviewer_b"): provider and model come from
AgentProviders/AgentModels for that slot, so one setting moves both of a slot's passes.
"""

import hashlib
import json

from schemas.item_schema import Item
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

PROMPT_NAME = "03_blind_answer"


def system_prompt() -> str:
    return load_prompt(PROMPT_NAME)


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def output_schema(item: Item) -> dict:
    letters = sorted(item.options)
    return {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "enum": letters},
            "also_defensible": {"type": "array", "items": {"type": "string", "enum": letters}},
            "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            "explanation": {"type": "string"},
        },
        "required": ["answer", "also_defensible", "confidence", "explanation"],
        "additionalProperties": False,
    }


def user_message(item: Item) -> str:
    payload = {"stem": item.stem, "options": item.options}  # never the key, rationale or references
    return "<question>\n%s\n</question>" % json.dumps(payload, indent=2, ensure_ascii=False)


def answer(item: Item, reviewer: str, client, tracker: UsageTracker) -> dict:
    """The reviewer's raw JSON answer. Model errors propagate to the pipeline."""
    return llm_clients.call_model(client, tracker, agent=reviewer, system=system_prompt(),
                                  user=user_message(item), schema=output_schema(item))
