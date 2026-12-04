"""Rubric routing, done by code: where each claim, and so each item, goes for human review.

Routes and their order come from configs/rubric.json "routing" and "routing_precedence"
(committee drafts). When several routes match, the first in precedence wins; a claim that
matches none goes to "default_route". Nothing is dropped and nothing is labelled safe.
When in doubt the more urgent route wins (project principle: uncertainty goes to a person).

Decisions made here that the rubric text does not spell out (see docs/committee-decisions.md):

1. Role-aware status (rubric "role_aware_status", default true). Routing reads the evidence
   status AS IT BEARS ON THE ITEM. For a claim the item presents as correct that is the judge's
   status. For a distractor, a contradicted claim is the item working as intended ("supported"
   for the item); otherwise every wrong dose in a distractor would page a physician. A distractor
   claim the library SUPPORTS is "distractor_supported": extraction may split an option into
   parts, and a true part does not make the option right, so it goes to an SME with that reason.
   Code is exact where it can be: a correct dose offered as a distractor is a dose finding with
   its own severity. With the switch off, statuses are used as the judge gave them.
2. High risk is decided by code, not by the model's topic tag. A claim is high-risk when its
   topic is in "high_risk_topics" OR code sees a signal in its text ("high_risk_signals"):
   it names a drug or vaccine the library knows, states a dose, mentions a vaccine, or is care
   given to the patient (kind "care": a contradicted care claim means the item treats unsafe
   care as normal, as in ITEM-008), or is the keyed answer (a contradicted key means the item
   teaches a wrong answer as right, whatever the topic, as in ITEM-012).
3. Severity so far is the code floor from dose and age-restriction findings. Reviewer severity
   and agreement arrive in build step 4; until then no claim reaches "logged_with_sampled_audit".

Item risk is the worst known severity among its claims and item-level findings, never a sum,
and None when nothing has been rated yet (which is not the same as "no risk").
"""

import re

from checks.item_text import DOSE, names
from checks.quote_check import normalize
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from schemas.review_schema import (DoseFinding, ItemReview, ReferenceFinding, RestrictionFinding, RoutedClaim,
                                   UncheckedClaim)
from services import library_service, rubric_service

_DISTRACTOR_STATUS = {"supported": "distractor_supported", "contradicted": "supported"}
_VACCINE = re.compile(r"\b(?:vaccin\w*|immuni[sz]\w*)\b", re.I)


def item_status(role: str, status: str | None) -> str | None:
    """The evidence status as it bears on the item, given whether the item presents the claim as correct."""
    if status is None or role != "presented_as_wrong":
        return status
    if not rubric_service.load_rubric().get("role_aware_status", True):
        return status
    return _DISTRACTOR_STATUS.get(status, status)


def high_risk_signals(claim: Claim) -> list[str]:
    """Why code treats this claim as high-risk, whatever topic the model gave it. Empty if none."""
    rubric = rubric_service.load_rubric()
    enabled = set(rubric.get("high_risk_signals", []))
    text = "%s %s" % (claim.proposition, claim.quote)
    signals = []
    if claim.topic in rubric.get("high_risk_topics", []):
        signals.append("topic %s" % claim.topic)
    if "names_library_drug" in enabled:
        drugs = sorted(d for d in library_service.library_drugs() if names(text, d))
        if drugs:
            signals.append("names %s" % ", ".join(drugs))
    if "states_dose" in enabled and DOSE.search(text):
        signals.append("states a dose")
    if "mentions_vaccine" in enabled and _VACCINE.search(text):
        signals.append("mentions a vaccine")
    if "care_practice" in enabled and claim.kind == "care":
        signals.append("care given to the patient")
    if "keyed_answer" in enabled and claim.part == "key":
        signals.append("the keyed answer")
    return signals


def _first_match(severity: int | None, status: str | None, high_risk: bool,
                 reviewer_gap: int | None = None, reviewers_agree: bool | None = None,
                 verified: bool = False) -> tuple[str, list[str]]:
    """The first route in precedence whose rule matches. Only a verified judgement may be logged."""
    rubric = rubric_service.load_rubric()
    rules = rubric["routing"]
    for route in rubric["routing_precedence"]:
        rule = rules[route]
        if route == "urgent_physician":
            if severity is not None and severity >= rule["min_severity"]:
                return route, ["severity %d >= %d" % (severity, rule["min_severity"])]
            if high_risk and status in rule["or_status_on_dosing_or_immunization"]:
                return route, ["%s on a high-risk claim" % status]
        elif route == "standard_sme":
            if severity is not None and severity == rule["severity"]:
                return route, ["severity %d" % severity]
            if reviewer_gap is not None and reviewer_gap >= rule["or_reviewer_severity_gap"]:
                return route, ["reviewers differ by %d severity points" % reviewer_gap]
        elif route == "content_specialist":
            if status == rule["status"]:
                return route, ["library does not address it (%s)" % status]
        elif route == "logged_with_sampled_audit":
            if (verified and severity is not None and severity <= rule["max_severity"] and status == rule["status"]
                    and reviewers_agree is rule["reviewers_agree"]):
                return route, ["low severity, supported, reviewers agree"]
    return rubric["default_route"], ["no route matched; default"]


def _findings_for(claim: Claim, part_claims: list[Claim], findings: list) -> list:
    """Code findings from the claim's part and option; within a part, those whose text its quote shares.

    A finding no claim of its part overlaps goes to every claim of that part (risk-averse).
    """
    same_part = [f for f in findings if f.part == claim.part and f.option == claim.option]
    if len(part_claims) <= 1:
        return same_part

    def overlaps(f, c: Claim) -> bool:
        a, b = normalize(f.text).lower(), normalize(c.quote).lower()
        return a in b or b in a

    mine = [f for f in same_part if overlaps(f, claim)]
    orphans = [f for f in same_part if not any(overlaps(f, c) for c in part_claims)]
    return mine + orphans


def route_claim(claim: Claim, judgement: ClaimJudgement | None, dose_findings: list[DoseFinding],
                restriction_findings: list[RestrictionFinding] | None = None) -> RoutedClaim:
    restriction_findings = restriction_findings or []
    status = judgement.status if judgement and judgement.outcome != "failed" else None
    effective = item_status(claim.role, status)
    signals = high_risk_signals(claim)
    severities = [f.severity for f in [*dose_findings, *restriction_findings] if f.severity is not None]
    severity = max(severities) if severities else None
    route, reasons = _first_match(severity, effective, bool(signals),
                                  verified=bool(judgement and judgement.outcome == "verified"))
    if signals:
        reasons.append("high-risk: %s" % "; ".join(signals))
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
    for f in restriction_findings:
        reasons.append("code age check: %s (%s)" % (", ".join(f.problems), "; ".join(f.notes)))
    return RoutedClaim(claim_id=claim.id, part=claim.part, option=claim.option, role=claim.role, topic=claim.topic,
                       evidence_status=status, item_status=effective, severity=severity, route=route,
                       reasons=reasons, dose_findings=dose_findings, restriction_findings=restriction_findings,
                       high_risk_signals=signals)


def _most_urgent(routes: list[str]) -> str:
    order = rubric_service.load_rubric()["routing_precedence"]
    return min(routes, key=order.index)


def review_item(item: Item, claim_set: ClaimSet, judgements: list[ClaimJudgement],
                dose_findings: list[DoseFinding], reference_findings: list[ReferenceFinding],
                restriction_findings: list[RestrictionFinding] | None = None,
                unchecked: list[UncheckedClaim] | None = None) -> ItemReview:
    """Route every judged claim and every code finding; the item takes the most urgent route."""
    restriction_findings = restriction_findings or []
    unchecked = unchecked or []
    skipped = {u.claim_id for u in unchecked}
    default = rubric_service.load_rubric()["default_route"]
    by_claim = {j.claim_id: j for j in judgements}
    routed, attached = [], set()
    for claim in claim_set.claims:
        if claim.id in skipped:
            continue
        part_claims = [c for c in claim_set.claims if c.part == claim.part and c.option == claim.option]
        doses = _findings_for(claim, part_claims, dose_findings)
        limits = _findings_for(claim, part_claims, restriction_findings)
        attached.update(id(f) for f in [*doses, *limits])
        routed.append(route_claim(claim, by_claim.get(claim.id), doses, limits))

    routes = [r.route for r in routed]
    severities = [r.severity for r in routed if r.severity is not None]
    reasons = []
    for f in [*dose_findings, *restriction_findings]:  # a code finding with no claim still routes the item
        if id(f) not in attached and f.severity is None and {"not_checked", "age_unknown", "rule_overdue"} & set(f.problems):
            reasons.append("unclaimed code finding in %s: %s (%s)" % (f.part, ", ".join(f.problems), "; ".join(f.notes)))
        if id(f) not in attached and f.severity is not None:
            route, why = _first_match(f.severity, None, True)
            routes.append(route)
            severities.append(f.severity)
            reasons.append("unclaimed code finding in %s: %s (%s)" % (f.part, ", ".join(f.problems), why[0]))
    for r in reference_findings:
        routes.append(default)
        if r.problem == "overdue_for_review":
            reasons.append("item cites %s, which is overdue for review (due %s)" % (r.doc_id, r.review_due))
            continue
        reasons.append("item cites %s %s%s" % (r.problem.replace("_", " "), r.doc_id,
                                              "; superseded by %s" % r.superseded_by if r.superseded_by else ""))
    if claim_set.status != "ok":
        routes.append(default)
        reasons.append("claim extraction %s: %s" % (claim_set.status, "; ".join(claim_set.problems)))
    if not routes:
        routes.append(default)
        reasons.append("nothing to route; default")

    return ItemReview(item_id=item.id, item_version=item.version, claim_set=claim_set, judgements=judgements,
                      dose_findings=dose_findings, restriction_findings=restriction_findings,
                      reference_findings=reference_findings, routed_claims=routed, unchecked_claims=unchecked,
                      risk=max(severities) if severities else None, route=_most_urgent(routes), reasons=reasons,
                      library_version=library_service.library_version())
