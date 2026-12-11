"""Claim judge: one claim in, an evidence status with library citations out.

The only tool-using agent in the build plan. It searches the evidence library itself, through
tools scoped to it in tools/library_tools.py, because which passages matter depends on what
earlier searches returned. The loop runs in utils/llm_clients.run_tool_loop.

The judge sees the claim's proposition and the verbatim quote it was taken from, but not the
item's key or the rest of the item: it checks a statement against evidence, and harm and role
are decided later. Turning its answer into a trusted judgement is checks/citation_check.py.

When web search is enabled it also gets search_web (tools/web_tools.py) and may return currency
flags; the ToolSession carries the item text its queries must not copy. The pipeline decides
which claims require a web check (high-risk ones) and says so in the input; code then checks the
tool trace, because the judge treats an optional search as skippable.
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
            "points": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "point": {"type": "string"},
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
                    "required": ["point", "status", "citations", "explanation"],
                    "additionalProperties": False,
                },
            },
            "explanation": {"type": "string"},
            "currency_flags": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"url": {"type": "string"}, "quote": {"type": "string"},
                                   "note": {"type": "string"}},
                    "required": ["url", "quote", "note"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["points", "explanation", "currency_flags"],
        "additionalProperties": False,
    }


def user_message(claim: Claim, web_check: str | None = None, context: dict | None = None) -> str:
    """web_check is "required", "optional" or None (no search_web tool). context: the item's case
    (patient profile and stem), sent so a claim is never judged without its patient."""
    payload = {"proposition": claim.proposition, "kind": claim.kind, "topic": claim.topic,
               "source_text": claim.quote}
    if context:
        payload["case_context"] = context
    if web_check:
        payload["web_check"] = web_check
    return "<claim>\n%s\n</claim>" % json.dumps(payload, indent=2, ensure_ascii=False)


def judge(claim: Claim, client, tracker: UsageTracker, session: ToolSession, web_check: str | None = None,
          context: dict | None = None) -> dict:
    """Return the judge's raw JSON answer. Model errors propagate to the pipeline."""
    return llm_clients.run_tool_loop(
        client, tracker, agent=AGENT, system=system_prompt(), user=user_message(claim, web_check, context),
        tools=session.definitions(), execute=session.execute, schema=output_schema(),
    )
