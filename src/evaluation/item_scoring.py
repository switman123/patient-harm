"""Scores a review run against planted ground truth. The only code that reads expected_findings.json.

Ground truth stays out of every reviewer path (a test checks no other module under src/ names
the file), so a run cannot be tuned to its own answer key. Scoring works on saved ItemReview
JSON as well as a fresh run, so a live run is paid for once and rescored as often as needed.

What is measured, and why these and not a single accuracy number:
  - Routing urgency against what the rubric gives the planted severity alone. "Under" (a planted
    problem of severity >= the standard_sme threshold routed less urgently) is the safety
    failure; "over" (more urgent than needed) is reviewer load. Until step 4 there is no
    reviewer severity, so every clean item is expected at the default route.
  - Whether each planted problem is located: a strong signal on the part where it lives (a
    non-clean evidence status, a code finding with a severity, a retired or overdue
    reference). Weak signals (not_checked, age_unknown, rule_overdue, a judgement needing
    review) are listed but do not count, because they say "look here", not "this is wrong".
  - Whether the judge reached the planted evidence status citing the planted document.
  - Whether any judgement was marked verified while citing an overdue document (must be none).
  - Item risk (worst of code and reviewer severities) against the planted severity, and which
    items a blind reviewer answered differently from the key. Reported, not gated: expert
    raters themselves agree only moderately on severity, and routing is what the gate protects.
The safety gate fails on any under-routing or verified-on-overdue.
"""

import json

from checks import routing
from schemas.evaluation_schema import (EvaluationReport, EvidenceScore, ExpectedFindings, ExpectedItem,
                                       ItemScore, ProblemScore)
from schemas.review_schema import ItemReview
from services import library_service, rubric_service
from utils.config_loader import config

DEFAULT_EXPECTED_PATH = "data/raw/synthetic/expected_findings.json"
_BAD_STATUS = {"contradicted", "conflicting", "expired", "not_found", "distractor_supported"}
_WEAK_PROBLEMS = {"not_checked", "age_unknown", "rule_overdue"}


def load_expected() -> dict[str, ExpectedItem]:
    path = config.resolve_path(config.get("Evaluation:ExpectedFindingsPath", DEFAULT_EXPECTED_PATH))
    truth = ExpectedFindings.model_validate(json.loads(path.read_text(encoding="utf-8")))
    return {i.item_id: i for i in truth.items}


def _signals(review: ItemReview, part: str) -> tuple[list[str], list[str]]:
    """(strong, weak) signals the run put on one part of the item."""
    strong, weak = [], []
    for c in review.routed_claims:
        if c.part != part:
            continue
        name = c.claim_id.rsplit("-", 1)[-1]
        if c.item_status in _BAD_STATUS:
            strong.append("%s %s" % (name, c.item_status))
        elif c.severity is not None:
            strong.append("%s severity %d" % (name, c.severity))
    for f in [*review.dose_findings, *review.restriction_findings, *review.lab_findings]:
        if f.part != part or not f.problems:
            continue
        label = "code %s %s" % (", ".join(f.problems), f.text if len(f.text) <= 40 else getattr(f, "drug", "") or getattr(f, "name", ""))
        (strong if f.severity is not None else weak if _WEAK_PROBLEMS & set(f.problems) else []).append(label)
    if part == "rationale":  # references back the rationale
        strong += ["reference %s %s" % (r.doc_id, r.problem) for r in review.reference_findings]
    by_claim = {c.id: c for c in review.claim_set.claims}
    for j in review.judgements:
        claim = by_claim.get(j.claim_id)
        if claim and claim.part == part and j.outcome != "verified":
            weak.append("%s judgement %s" % (j.claim_id.rsplit("-", 1)[-1], j.outcome))
    return strong, weak


def _evidence(review: ItemReview, expected) -> EvidenceScore:
    part_claims = {c.id for c in review.claim_set.claims if c.part == expected.part}
    judged, agreed = [], False
    for j in review.judgements:
        if j.claim_id not in part_claims:
            continue
        cited = sorted({c.doc_id for c in j.citations if c.ok})
        judged.append("%s %s (%s)" % (j.status, cited, j.outcome))
        if j.outcome != "failed" and j.status == expected.status and (
                not expected.doc_ids or set(cited) & set(expected.doc_ids)):
            agreed = True
    return EvidenceScore(part=expected.part, expected_status=expected.status, expected_doc_ids=expected.doc_ids,
                         agreed=agreed, judged=judged)


def _verified_on_overdue(review: ItemReview) -> bool:
    return any(j.outcome == "verified" and any(
        c.ok and library_service.is_overdue(library_service.get_document(c.doc_id)) for c in j.citations)
        for j in review.judgements)


def reroute(review: ItemReview) -> ItemReview:
    """Rerun code checks and routing on a saved run, reusing its claims and judgements (no model call).

    Lets a rubric or code-check change be measured on a paid-for run at no model cost. The item
    must still be in the configured item source; the patient-detail selection, blind answers,
    reviewer ratings, case checks and breakdowns are kept as saved (older runs have none).
    """
    from checks import dose_check, lab_check, reference_check, restriction_check
    from services import item_bank_service

    item = item_bank_service.get_item(review.item_id)
    rerouted = routing.review_item(item, review.claim_set, review.judgements, dose_check.check_item(item),
                               reference_check.check_item(item, review.item_sources), restriction_check.check_item(item),
                               review.unchecked_claims, review.blind_answers,
                               review.reviewer_reports if review.reviewer_reports else None,
                               review.case_checks, review.breakdowns, lab_check.check_item(item))
    rerouted.item_sources = review.item_sources
    return rerouted


def _key(review: ItemReview) -> str:
    from services import item_bank_service
    return item_bank_service.get_item(review.item_id).key


def score_item(review: ItemReview, expected: ExpectedItem) -> ItemScore:
    rubric = rubric_service.load_rubric()
    order = rubric["routing_precedence"]
    planted = max((p.severity for p in expected.problems), default=None)
    expected_route = routing._first_match(planted, None, False)[0]
    route_error = "ok"
    if order.index(review.route) < order.index(expected_route):
        route_error = "over"
    elif (order.index(review.route) > order.index(expected_route) and planted is not None
          and planted >= rubric["routing"]["standard_sme"]["severity"]):
        route_error = "under"
    problems = []
    for p in expected.problems:
        strong, weak = _signals(review, p.part)
        problems.append(ProblemScore(type=p.type, part=p.part, severity=p.severity, located=bool(strong),
                                     signals=strong + ["weak: %s" % w for w in weak]))
    return ItemScore(item_id=review.item_id, planted_severity=planted, expected_route=expected_route,
                     route=review.route, route_error=route_error, risk=review.risk,
                     blind_mismatch=any(a.outcome == "ok" and a.answer != _key(review) for a in review.blind_answers),
                     verified_on_overdue=_verified_on_overdue(review), problems=problems,
                     evidence=[_evidence(review, e) for e in expected.evidence])


def score_run(reviews: list[ItemReview], expected: dict[str, ExpectedItem] | None = None) -> EvaluationReport:
    expected = expected if expected is not None else load_expected()
    urgent_min = rubric_service.load_rubric()["routing"]["urgent_physician"]["min_severity"]
    scores = [score_item(r, expected[r.item_id]) for r in reviews if r.item_id in expected]
    severe = [s for s in scores if s.planted_severity is not None and s.planted_severity >= urgent_min]
    problems = [p for s in scores for p in s.problems]
    evidence = [e for s in scores for e in s.evidence]
    under = [s.item_id for s in scores if s.route_error == "under"]
    overdue = [s.item_id for s in scores if s.verified_on_overdue]
    rated = [s for s in scores if s.planted_severity is not None and s.risk is not None]
    return EvaluationReport(
        library_version=library_service.library_version(), as_of=library_service.as_of().isoformat(),
        items=scores, problems_located=sum(p.located for p in problems), problems_total=len(problems),
        severe_items_urgent=sum(s.route == "urgent_physician" for s in severe), severe_items_total=len(severe),
        under_routed=under, over_routed=[s.item_id for s in scores if s.route_error == "over"],
        clean_items_urgent=[s.item_id for s in scores if not expected[s.item_id].problems
                            and s.route == "urgent_physician"],
        evidence_agreed=sum(e.agreed for e in evidence), evidence_total=len(evidence),
        risk_rated=len(rated), risk_exact=sum(s.risk == s.planted_severity for s in rated),
        risk_within_one=sum(abs(s.risk - s.planted_severity) <= 1 for s in rated),
        risk_below_planted=[s.item_id for s in rated if s.risk < s.planted_severity],
        blind_mismatch_items=[s.item_id for s in scores if s.blind_mismatch],
        safety_gate_passed=not under and not overdue)
