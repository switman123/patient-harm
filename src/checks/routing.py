"""Rubric routing, done by code: where each claim, and so each item, goes for human review.

Routes and their order come from configs/rubric.json "routing" and "routing_precedence"
(committee drafts). When several routes match, the first in precedence wins; a claim that
matches none goes to "default_route". Nothing is dropped and nothing is labelled safe.

Two decisions made here that the rubric text does not spell out (flagged for the committee):

1. Routing reads the evidence status AS IT BEARS ON THE ITEM, not on the proposition. The
   judge says whether the library supports a proposition. For a claim the item presents as
   correct that is the same thing. For a distractor, a contradicted claim is the item working
   as intended ("supported" for the item); without this, every wrong dose in a distractor would
   be "contradicted on dosing" and go to an urgent physician. A distractor claim the library
   SUPPORTS is "distractor_supported", not "contradicted": extraction may split an option into
   parts ("velatrine is given intravenously"), and a true part does not make the option right.
   It goes to an SME with that reason. Code is exact where it can be: a correct dose offered
   as a distractor is a dose finding with its own severity (checks/dose_check.py).
2. Severity so far is only the code floor from dose findings (checks/dose_check.py). Reviewer
   severities and reviewer agreement arrive in build step 4, so until then no claim can reach
   "logged_with_sampled_audit", which requires reviewers to agree.

Item risk is the worst known severity among its claims and item-level findings, never a sum,
and None when nothing has been rated yet (which is not the same as "no risk").
"""

from checks.quote_check import normalize
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from schemas.review_schema import DoseFinding, ItemReview, ReferenceFinding, RoutedClaim
from services import library_service, rubric_service

_DISTRACTOR_STATUS = {"supported": "distractor_supported", "contradicted": "supported"}


def item_status(role: str, status: str | None) -> str | None:
    """The evidence status as it bears on the item, given whether the item presents the claim as correct."""
    if status is None or role != "presented_as_wrong":
        return status
    return _DISTRACTOR_STATUS.get(status, status)


def _first_match(severity: int | None, status: str | None, topic: str | None,
                 reviewer_gap: int | None = None, reviewers_agree: bool | None = None) -> tuple[str, list[str]]:
    rubric = rubric_service.load_rubric()
    rules = rubric["routing"]
    high_risk = set(rubric.get("high_risk_topics", []))
    for route in rubric["routing_precedence"]:
        rule = rules[route]
        if route == "urgent_physician":
            if severity is not None and severity >= rule["min_severity"]:
                return route, ["severity %d >= %d" % (severity, rule["min_severity"])]
            if topic in high_risk and status in rule["or_status_on_dosing_or_immunization"]:
                return route, ["%s on high-risk topic %s" % (status, topic)]
        elif route == "standard_sme":
            if severity is not None and severity == rule["severity"]:
                return route, ["severity %d" % severity]
            if reviewer_gap is not None and reviewer_gap >= rule["or_reviewer_severity_gap"]:
                return route, ["reviewers differ by %d severity points" % reviewer_gap]
        elif route == "content_specialist":
            if status == rule["status"]:
                return route, ["library does not address it (%s)" % status]
        elif route == "logged_with_sampled_audit":
            if (severity is not None and severity <= rule["max_severity"] and status == rule["status"]
                    and reviewers_agree is rule["reviewers_agree"]):
                return route, ["low severity, supported, reviewers agree"]
    return rubric["default_route"], ["no route matched; default"]


def _findings_for(claim: Claim, part_claims: list[Claim], findings: list[DoseFinding]) -> list[DoseFinding]:
    """Dose findings from the claim's part and option; within a part, those whose text its quote shares."""
    same_part = [f for f in findings if f.part == claim.part and f.option == claim.option]
    if len(part_claims) <= 1:
        return same_part

    def overlaps(f: DoseFinding, c: Claim) -> bool:
        a, b = normalize(f.text).lower(), normalize(c.quote).lower()
        return a in b or b in a

    mine = [f for f in same_part if overlaps(f, claim)]
    orphans = [f for f in same_part if not any(overlaps(f, c) for c in part_claims)]
    return mine + orphans


def route_claim(claim: Claim, judgement: ClaimJudgement | None, dose_findings: list[DoseFinding]) -> RoutedClaim:
    status = judgement.status if judgement and judgement.outcome != "failed" else None
    effective = item_status(claim.role, status)
    severities = [f.severity for f in dose_findings if f.severity is not None]
    severity = max(severities) if severities else None
    route, reasons = _first_match(severity, effective, claim.topic)
    if effective == "distractor_supported":
        reasons.append("the library supports a statement in distractor %s; check whether that option "
                       "could also be correct" % claim.option)
    if judgement is None:
        reasons.append("not judged")
    elif judgement.outcome == "failed":
        reasons.append("judge failed: %s" % "; ".join(judgement.problems))
    elif judgement.outcome == "needs_review":
        reasons.append("judgement needs review: %s" % "; ".join(judgement.problems))
    for f in dose_findings:
        if f.problems:
            reasons.append("code dose check: %s (%s; expected %s)" % (", ".join(f.problems), f.stated, f.expected))
    return RoutedClaim(claim_id=claim.id, part=claim.part, option=claim.option, role=claim.role, topic=claim.topic,
                       evidence_status=status, item_status=effective, severity=severity, route=route,
                       reasons=reasons, dose_findings=dose_findings)


def _most_urgent(routes: list[str]) -> str:
    order = rubric_service.load_rubric()["routing_precedence"]
    return min(routes, key=order.index)


def review_item(item: Item, claim_set: ClaimSet, judgements: list[ClaimJudgement],
                dose_findings: list[DoseFinding], reference_findings: list[ReferenceFinding]) -> ItemReview:
    by_claim = {j.claim_id: j for j in judgements}
    routed, attached = [], set()
    for claim in claim_set.claims:
        part_claims = [c for c in claim_set.claims if c.part == claim.part and c.option == claim.option]
        mine = _findings_for(claim, part_claims, dose_findings)
        attached.update(id(f) for f in mine)
        routed.append(route_claim(claim, by_claim.get(claim.id), mine))

    routes = [r.route for r in routed]
    severities = [r.severity for r in routed if r.severity is not None]
    reasons = []
    for f in dose_findings:  # a code finding with no claim to carry it still routes the item
        if id(f) not in attached and f.severity is not None:
            route, why = _first_match(f.severity, None, "dosing")
            routes.append(route)
            severities.append(f.severity)
            reasons.append("unclaimed dose finding in %s: %s (%s)" % (f.part, ", ".join(f.problems), why[0]))
    for r in reference_findings:
        routes.append(rubric_service.load_rubric()["default_route"])
        reasons.append("item cites %s %s%s" % (r.problem.replace("_", " "), r.doc_id,
                                              "; superseded by %s" % r.superseded_by if r.superseded_by else ""))
    if claim_set.status != "ok":
        routes.append(rubric_service.load_rubric()["default_route"])
        reasons.append("claim extraction %s: %s" % (claim_set.status, "; ".join(claim_set.problems)))
    if not routes:
        routes.append(rubric_service.load_rubric()["default_route"])
        reasons.append("nothing to route; default")

    route = _most_urgent(routes)
    return ItemReview(item_id=item.id, item_version=item.version, claim_set=claim_set, judgements=judgements,
                      dose_findings=dose_findings, reference_findings=reference_findings, routed_claims=routed,
                      risk=max(severities) if severities else None, route=route, reasons=reasons,
                      library_version=library_service.library_version())
