"""Checks a person's decision against the rubric before it is recorded.

Code, not a model, because these are policy rules: only the roles the rubric names may decide on a
review with a given route (an urgent review needs a physician), the verdict and action must be from
the committee's lists, "unable to decide" can only escalate or ask for more information, and a
decision can only point at a claim, a finding or an earlier decision that belongs to the same
review. A refused decision is not recorded; the person sees every problem at once.
"""

from schemas.decision_schema import HumanDecision, ReviewContext
from services import rubric_service

DEFAULTS = {
    "verdicts": ["agree", "partly_agree", "disagree", "unable_to_decide"],
    "actions": ["revise_item", "retire_item", "keep_item", "escalate", "more_information", "none"],
    "roles": ["physician", "sme", "content_specialist", "other"],
    "route_roles": {"urgent_physician": ["physician"]},
    "unable_to_decide_actions": ["escalate", "more_information"],
}


def settings() -> dict:
    return {**DEFAULTS, **rubric_service.load_rubric().get("human_decisions", {})}


def problems(decision: HumanDecision, review: ReviewContext) -> list[str]:
    s = settings()
    out = []
    if decision.verdict not in s["verdicts"]:
        out.append("verdict %r is not one of %s" % (decision.verdict, ", ".join(s["verdicts"])))
    if decision.action not in s["actions"]:
        out.append("action %r is not one of %s" % (decision.action, ", ".join(s["actions"])))
    if decision.role not in s["roles"]:
        out.append("role %r is not one of %s" % (decision.role, ", ".join(s["roles"])))
    allowed = s["route_roles"].get(review.route)
    if allowed is None:
        # A route the rubric does not list: be cautious and require the most senior role.
        allowed = s["route_roles"].get("urgent_physician", ["physician"])
    if decision.role not in allowed:
        out.append("a review routed %s needs a decision by: %s (got %s)" % (review.route, ", ".join(allowed),
                                                                         decision.role))
    if decision.verdict == "unable_to_decide" and decision.action not in s["unable_to_decide_actions"]:
        out.append("unable_to_decide can only lead to: %s" % ", ".join(s["unable_to_decide_actions"]))
    if decision.claim_id is not None and decision.claim_id not in review.claim_ids:
        out.append("claim %s is not part of review %s" % (decision.claim_id, review.item_review_id))
    if decision.finding_id is not None and decision.finding_id not in review.finding_ids:
        out.append("finding %s is not part of review %s" % (decision.finding_id, review.item_review_id))
    if decision.claim_id is not None and decision.finding_id is not None:
        out.append("a decision is about the whole review, one claim, or one finding, not a claim and a finding")
    if decision.supersedes is not None and decision.supersedes.lower() not in {d.lower() for d in review.decision_ids}:
        out.append("decision %s to supersede is not a decision on review %s" % (decision.supersedes,
                                                                                review.item_review_id))
    return out
