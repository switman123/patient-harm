"""Web check: the points the library and the item's references could not confirm, looked up on
trusted clinical websites (build step 3).

A separate agent from the claim judge so the judge's statuses rest only on the library and the
item's own references, and so this step has its own prompt and its one tool, search_web (Tavily,
restricted to `WebSearch:TrustedDomains`, every query through checks/query_guard.py). It sees the
claim, the points still not found and the case, but never the options, key or rationale. Code
checks every quote it returns against the saved page (checks/web_check.py); what it finds is
shown to people and never changes a status.
"""

import hashlib
import json

from schemas.claim_schema import Claim
from tools.library_tools import ToolSession
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

AGENT = "web_check"
PROMPT_NAME = "06_web_check"


def system_prompt() -> str:
    return load_prompt(PROMPT_NAME)


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def output_schema(points: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "points": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "point": {"type": "string", "enum": points},
                        "finding": {"type": "string", "enum": ["web_supports", "web_contradicts", "web_silent",
                                                                      "web_not_applicable"]},
                        "url": {"type": "string"},
                        "quote": {"type": "string"},
                        "explanation": {"type": "string"},
                    },
                    "required": ["point", "finding", "url", "quote", "explanation"],
                    "additionalProperties": False,
                },
            },
            "explanation": {"type": "string"},
        },
        "required": ["points", "explanation"],
        "additionalProperties": False,
    }


def user_message(claim: Claim, points: list[str], context: dict | None = None) -> str:
    payload = {"claim": {"id": claim.id, "part": claim.part, "kind": claim.kind,
                         "proposition": claim.proposition, "quote": claim.quote},
               "points_to_check": points}
    if context:
        payload["case_context"] = context
    return "<check>\n%s\n</check>" % json.dumps(payload, indent=2, ensure_ascii=False)


def check(claim: Claim, points: list[str], client, tracker: UsageTracker, session: ToolSession,
          context: dict | None = None) -> dict:
    """The model's raw JSON answer. Model errors propagate to the pipeline."""
    return llm_clients.run_tool_loop(
        client, tracker, agent=AGENT, system=system_prompt(), user=user_message(claim, points, context),
        tools=session.definitions(), execute=session.execute, schema=output_schema(points))
