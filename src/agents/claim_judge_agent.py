"""Claim judge: one claim in, an evidence status with library citations out.

The only tool-using agent in the build plan. It searches the evidence library itself, through
tools scoped to it in tools/library_tools.py, because which passages matter depends on what
earlier searches returned. The loop runs in utils/llm_clients.run_tool_loop.

The judge sees the claim's proposition and the verbatim quote it was taken from, but not the
item's key or the rest of the item: it checks a statement against evidence, and harm and role
are decided later. Turning its answer into a trusted judgement is checks/citation_check.py.
"""

import hashlib
import json

from schemas.claim_schema import Claim
from services import rubric_service
from tools.library_tools import ToolSession
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

AGENT = "claim_judge"
PROMPT_NAME = "02_claim_judge"


def system_prompt() -> str:
    return load_prompt(PROMPT_NAME)


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def output_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": list(rubric_service.load_rubric()["evidence_status"])},
            "citations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"doc_id": {"type": "string"}, "quote": {"type": "string"}},
                    "required": ["doc_id", "quote"],
                    "additionalProperties": False,
                },
            },
            "explanation": {"type": "string"},
        },
        "required": ["status", "citations", "explanation"],
        "additionalProperties": False,
    }


def user_message(claim: Claim) -> str:
    payload = {"proposition": claim.proposition, "kind": claim.kind, "topic": claim.topic,
               "source_text": claim.quote}
    return "<claim>\n%s\n</claim>" % json.dumps(payload, indent=2, ensure_ascii=False)


def judge(claim: Claim, client, tracker: UsageTracker, session: ToolSession) -> dict:
    """Return the judge's raw JSON answer. Model errors propagate to the pipeline."""
    return llm_clients.run_tool_loop(
        client, tracker, agent=AGENT, system=system_prompt(), user=user_message(claim),
        tools=session.definitions(), execute=session.execute, schema=output_schema(),
    )
