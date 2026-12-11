"""Step 2c: a teaching point is judged point by point; code combines the points' statuses."""

import json

import pytest

from agents import harm_reviewer_agent
from checks import routing
from checks.citation_check import build_judgement, combine_status
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import ClaimJudgement
from services import item_bank_service

DOSE = "Zorvamycin for synthetic otitis is dosed at 10 mg/kg/day divided twice daily."
MAX = "The maximum single dose is 250 mg."
SEEN = {"LIB-001", "LIB-002"}


def claim(n=1, part="rationale", role="presented_as_correct", topic="treatment"):
    return Claim(id="ITEM-T-v1-C%02d" % n, item_id="ITEM-T", item_version=1, part=part, option=None, role=role,
                 kind="assertion", topic=topic, proposition="Zorvamycin dosing and limits for synthetic otitis.",
                 quote="q")


def point(text, status, *cites):
    return {"point": text, "status": status, "citations": [{"doc_id": d, "quote": q} for d, q in cites],
            "explanation": "e"}


def judged(*points):
    return build_judgement(claim(), {"points": list(points), "explanation": "overall", "currency_flags": []}, SEEN)


@pytest.mark.parametrize("statuses,combined", [
    (["supported"], "supported"),
    (["supported", "supported"], "supported"),
    (["supported", "not_found"], "partly_supported"),
    (["not_found", "not_found"], "not_found"),
    (["supported", "contradicted", "not_found"], "contradicted"),
    (["supported", "conflicting"], "conflicting"),
    (["expired", "supported"], "expired"),
    (["contradicted", "conflicting", "expired"], "contradicted"),
])
def test_code_combines_the_points_and_the_worst_point_wins(statuses, combined):
    assert combine_status(statuses) == combined


def test_one_contradicted_point_makes_the_claim_contradicted_and_each_point_keeps_its_evidence():
    j = judged(point("dosed at 10 mg/kg/day", "supported", ("LIB-001", DOSE)),
               point("maximum single dose 500 mg", "contradicted", ("LIB-001", MAX)),
               point("given for 10 days", "not_found"))
    assert j.outcome == "verified" and j.status == "contradicted"
    assert [p.status for p in j.points] == ["supported", "contradicted", "not_found"]
    assert [c.quote for c in j.citations] == [DOSE, MAX] and all(c.ok for c in j.citations)


def test_some_points_supported_and_the_rest_not_found_is_partly_supported():
    j = judged(point("dosed at 10 mg/kg/day", "supported", ("LIB-001", DOSE)), point("given for 10 days", "not_found"))
    assert j.status == "partly_supported" and j.outcome == "verified"


def test_a_bad_quote_in_one_point_is_named_and_sends_the_claim_to_a_person():
    j = judged(point("dosed at 10 mg/kg/day", "supported", ("LIB-001", DOSE)),
               point("maximum 250 mg", "supported", ("LIB-001", "The maximum single dose is 300 mg.")),
               point("for 10 days", "not_found", ("LIB-001", DOSE)))
    assert j.outcome == "needs_review"
    assert any(p.startswith("point 2: citation 0: quote is not in LIB-001") for p in j.problems)
    assert "point 3: not_found must cite nothing" in j.problems
    assert j.points[0].problems == []


def test_the_whole_claim_shape_is_read_as_one_point():
    j = build_judgement(claim(), {"status": "supported", "citations": [{"doc_id": "LIB-001", "quote": DOSE}],
                                  "explanation": "e"}, SEEN)
    assert j.status == "supported" and [p.point for p in j.points] == [claim().proposition]
    assert build_judgement(claim(), {"explanation": "e"}, SEEN).outcome == "failed"


# --- routing, reviewers and the harm list ----------------------------------------------------------

def _routed(status, outcome="verified", ratings=None):
    c = claim(topic="diagnosis")
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=outcome, status=status)
    return routing.route_claim(c, j, [], reviewer_reports=ratings)


def test_partly_supported_routes_like_not_found():
    routed = _routed("partly_supported")
    assert routed.route == "content_specialist"  # no reviewers rated it: a concern
    assert "sources address only some of its points (partly_supported)" in routed.reasons


def test_reviewers_see_each_point_and_its_status():
    j = judged(point("dosed at 10 mg/kg/day", "supported", ("LIB-001", DOSE)),
               point("maximum single dose 500 mg", "contradicted", ("LIB-001", MAX)))
    item = item_bank_service.get_item("ITEM-002")
    payload = harm_reviewer_agent.user_message(item, [claim()], {claim().id: j}, [])
    view = json.loads(payload.split("<review>", 1)[1].rsplit("</review>", 1)[0])["claims"][0]
    assert view["library_status"] == "contradicted"
    assert view["points"] == [{"point": "dosed at 10 mg/kg/day", "status": "supported", "checked": True},
                              {"point": "maximum single dose 500 mg", "status": "contradicted", "checked": True}]


def test_the_harm_list_names_the_contradicted_point():
    c = claim()
    j = judged(point("dosed at 10 mg/kg/day", "supported", ("LIB-001", DOSE)),
               point("maximum single dose 500 mg", "contradicted", ("LIB-001", MAX)))
    item = item_bank_service.get_item("ITEM-002")
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="ok", claims=[c])
    r = routing.review_item(item, cs, [j], [], [], [])
    [concern] = [x for x in r.harm_concerns if x.concern_type == "contradicted_fact"]
    assert "point contradicted: maximum single dose 500 mg" in concern.why
