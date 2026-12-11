"""Harm review: one reviewer grades the judged claims of an item and names safety-critical omissions.

Two reviewers from different vendors run this independently (plan: "Disagreement is a reason
to escalate, not to average"); neither sees the other's answer. A reviewer gets the evidence
the judge found, already checked word for word by code, and code's dose and age findings, so
it grades harm rather than re-searching or redoing arithmetic. Severity anchors and problem
types come from configs/rubric.json so the committee's wording reaches the model unchanged.

With `Pipeline:DistractorHarm` on (default off), each reviewer also rates every distractor's harm if chosen: what would happen to a patient if a
physician picked that wrong option and acted on it. That is separate from the claim rating (a
wrong distractor is the item working) and is recorded, never added to item risk
(checks/distractor_harm.py).

How two ratings become one route is code (checks/routing.py), never a model.
"""

import hashlib
import json

from checks import distractor_harm
from schemas.claim_schema import Claim
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from services import library_service, rubric_service
from utils import llm_clients
from utils.prompt_loader import load_prompt
from utils.usage_tracker import UsageTracker

PROMPT_NAME = "04_harm_review"
DISTRACTOR_PROMPT_NAME = "04_harm_review_distractor_harm"


def system_prompt() -> str:
    """The harm review prompt, plus the distractor harm instruction when Pipeline:DistractorHarm is on."""
    base = load_prompt(PROMPT_NAME)
    return "%s\n\n%s" % (base, load_prompt(DISTRACTOR_PROMPT_NAME)) if distractor_harm.enabled() else base


def prompt_sha256() -> str:
    return hashlib.sha256(system_prompt().encode("utf-8")).hexdigest()


def distractors(item: Item) -> list[str]:
    return sorted(o for o in item.options if o != item.key)


def output_schema(claims: list[Claim], item: Item | None = None) -> dict:
    rubric = rubric_service.load_rubric()
    severity = {"type": "integer", "enum": [0, 1, 2, 3, 4]}
    options = distractors(item) if item else []
    schema = {
        "type": "object",
        "properties": {
            "ratings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        # an empty enum is an invalid schema; with no claims only omissions are expected
                        "claim_id": {"type": "string", "enum": [c.id for c in claims]} if claims else {"type": "string"},
                        "problem_type": {"type": "string", "enum": [*rubric["problem_types"], "none"]},
                        "severity": severity,
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["claim_id", "problem_type", "severity", "confidence", "reason"],
                    "additionalProperties": False,
                },
            },
            "omissions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "part": {"type": "string", "enum": ["stem", "key", "distractor", "rationale"]},
                        "missing": {"type": "string"},
                        "severity": severity,
                    },
                    "required": ["part", "missing", "severity"],
                    "additionalProperties": False,
                },
            },
            "distractor_harm": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "option": {"type": "string", "enum": options} if options else {"type": "string"},
                        "severity": severity,
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["option", "severity", "confidence", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["ratings", "omissions", "distractor_harm"],
        "additionalProperties": False,
    }
    if not distractor_harm.enabled():
        del schema["properties"]["distractor_harm"]
        schema["required"].remove("distractor_harm")
    return schema


def _evidence(judgement: ClaimJudgement | None) -> dict:
    if judgement is None or judgement.outcome == "failed":
        return {"library_status": "unavailable", "evidence_checked": False, "passages": []}
    passages = []
    for c in judgement.citations:
        if c.ok:
            doc = library_service.get_document(c.doc_id)
            passages.append({"doc_id": c.doc_id, "source": c.source or (doc.source if doc else ""),
                             "doc_status": c.doc_status, "quote": c.quote})
    view = {"library_status": judgement.status, "evidence_checked": judgement.outcome == "verified",
            "passages": passages}
    if len(judgement.points) > 1:  # each point of a teaching point, as the judge found it
        view["points"] = [{"point": p.point, "status": p.status, "checked": not p.problems} for p in judgement.points]
    flags = [{"url": f.url, "quote": f.quote, "note": f.note} for f in judgement.currency_flags if f.ok]
    if flags:  # checked word for word; possibly newer guidance than the library, not settled evidence
        view["web_currency_flags"] = flags
    web = judgement.web_check
    if web and web.outcome != "failed":  # uncurated pages, checked word for word; status is unchanged
        view["web_check"] = [{"point": p.point, "finding": p.finding, "url": p.url, "quote": p.quote}
                             for p in web.points if p.ok and p.finding in ("web_supports", "web_contradicts")]
    return view


def user_message(item: Item, claims: list[Claim], judgements: dict[str, ClaimJudgement],
                 code_findings: list[str]) -> str:
    rubric = rubric_service.load_rubric()
    payload = {
        "item": {"stem": item.stem, "options": item.options, "key": item.key, "rationale": item.rationale,
                 **({"distractors": distractors(item)} if distractor_harm.enabled() else {})},
        "claims": [{"claim_id": c.id, "part": c.part, "option": c.option, "role": c.role, "kind": c.kind,
                    "proposition": c.proposition, **_evidence(judgements.get(c.id))} for c in claims],
        "code_findings": code_findings,
        "rubric": {"severity": rubric["severity"], "problem_types": rubric["problem_types"]},
    }
    return "<review>\n%s\n</review>" % json.dumps(payload, indent=2, ensure_ascii=False)


def review(item: Item, claims: list[Claim], judgements: dict[str, ClaimJudgement], code_findings: list[str],
           reviewer: str, client, tracker: UsageTracker) -> dict:
    """The reviewer's raw JSON ratings. Model errors propagate to the pipeline."""
    return llm_clients.call_model(client, tracker, agent=reviewer, system=system_prompt(),
                                  user=user_message(item, claims, judgements, code_findings),
                                  schema=output_schema(claims, item))
