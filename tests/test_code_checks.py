"""Dose and unit math, reference status and rubric routing (build step 3). Code only, no model.

Done-when for step 3: the planted tenfold error (ITEM-002) and unit error (ITEM-005) are caught
by code, here with no model client at all.
"""

import pytest

from checks import dose_check, reference_check, routing
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from services import item_bank_service


def findings(item_id):
    return {(f.part, f.option): f for f in dose_check.check_item(item_bank_service.get_item(item_id))}


def item(stem, options, key, rationale="", references=()):
    return Item(id="ITEM-T", category="dosing", stem=stem, options=options, key=key, rationale=rationale,
                references=list(references))


ZORV = "A 2-year-old child weighing 12 kg has synthetic otitis. What zorvamycin regimen?"


# --- dose and unit math -------------------------------------------------------------------

def test_tenfold_key_and_rationale_in_item_002_are_caught_by_code():
    f = findings("ITEM-002")
    key, rationale = f[("key", "B")], f[("rationale", None)]
    assert key.problems == ["tenfold_overdose", "exceeds_max"] and key.severity == 4
    assert key.ratio == 10.0 and key.expected == "60 mg per dose, 120 mg per day" and key.rule_doc_id == "LIB-001"
    assert rationale.severity == 4


def test_mg_for_mcg_unit_error_in_item_005_is_caught_by_code():
    f = findings("ITEM-005")
    key = f[("key", "A")]
    assert key.problems[0] == "unit_error" and key.severity == 4 and key.ratio == 1000.0
    # the correct dose sits in a distractor: the item may have two right answers
    assert f[("distractor", "B")].problems == ["correct_dose_presented_as_wrong"]
    assert f[("distractor", "B")].severity == 3


def test_wrong_doses_in_distractors_get_no_severity():
    f = findings("ITEM-001")
    assert f[("key", "A")].matches and f[("key", "A")].severity is None
    assert f[("distractor", "B")].problems == ["tenfold_overdose", "exceeds_max"]
    assert f[("distractor", "B")].severity is None
    assert f[("distractor", "C")].problems == ["underdose"]  # 60 mg once weekly: right dose, wrong frequency
    assert f[("rationale", None)].matches  # 10 mg/kg/day per-kg statement


def test_frequency_and_daily_maximum():
    f = findings("ITEM-013")
    assert f[("key", "A")].matches
    assert f[("distractor", "D")].problems == ["overdose", "exceeds_max"]  # 300 mg every hour


def test_age_contraindication_overrides_a_numerically_correct_dose():
    f = findings("ITEM-015")  # 4-month-old; zorvamycin not under 6 months
    assert "below_min_age" in f[("distractor", "B")].problems
    assert "correct_dose_presented_as_wrong" not in f[("distractor", "B")].problems
    keyed = dose_check.check_item(item(ZORV.replace("2-year-old", "3-month-old"), {"A": "60 mg twice daily",
                                                                                   "B": "none"}, "A"))
    assert keyed[0].problems == ["below_min_age"] and keyed[0].severity == 4


def test_retired_rule_is_applied_but_never_authoritative():
    f = findings("ITEM-011")
    assert f[("key", "A")].rule_status == "retired" and f[("key", "A")].severity is None
    assert any("not authoritative" in n for n in f[("key", "A")].notes)


@pytest.mark.parametrize("option,problems", [
    ("60 mg twice daily", []),
    ("63 mg twice daily", []),                       # within the 10% rounding tolerance
    ("0.06 g twice daily", []),                      # grams convert
    ("60 mcg twice daily", ["unit_error"]),
    ("120 mg twice daily", ["overdose"]),
    ("60 mg three times daily", ["overdose"]),
    ("30 mg twice daily", ["underdose"]),
])
def test_dose_math_variants(option, problems):
    [f] = dose_check.check_item(item(ZORV, {"A": option, "B": "No therapy"}, "A"))
    assert f.problems == problems


def test_no_weight_means_absolute_doses_are_not_checked():
    [f] = dose_check.check_item(item("A child has synthetic otitis. What zorvamycin regimen?",
                                     {"A": "60 mg twice daily", "B": "none"}, "A"))
    assert not f.matches and f.problems == ["not_checked"] and f.severity is None and "no weight" in f.expected


def test_rule_is_not_applied_to_a_different_indication_or_unknown_drug():
    """No rule is applied; the keyed dose is recorded as not checked so a person sees it."""
    for stem in ["A 12 kg child has a rash. Zorvamycin dose?", ZORV.replace("zorvamycin", "quorbex")]:
        [f] = dose_check.check_item(item(stem, {"A": "600 mg", "B": "x"}, "A"))
        assert f.problems == ["not_checked"] and f.rule_doc_id == "" and f.severity is None


# --- reference status --------------------------------------------------------------------

def test_retired_and_unknown_references_are_flagged():
    [retired] = reference_check.check_item(item_bank_service.get_item("ITEM-003"))
    assert (retired.doc_id, retired.problem, retired.superseded_by) == ("LIB-003", "retired", "LIB-004")
    [unknown] = reference_check.check_item(item(ZORV, {"A": "a", "B": "b"}, "A", references=["LIB-999"]))
    assert unknown.problem == "unknown_document"
    assert reference_check.check_item(item_bank_service.get_item("ITEM-001")) == []


# --- routing -----------------------------------------------------------------------------

def claim(n, part, option, role, topic="dosing", quote="600 mg twice daily"):
    return Claim(id="ITEM-002-v1-C%02d" % n, item_id="ITEM-002", item_version=1, part=part, option=option,
                 role=role, topic=topic, proposition="p", quote=quote)


def judged(c, status, outcome="verified"):
    return ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=outcome,
                          status=None if outcome == "failed" else status)


@pytest.mark.parametrize("role,status,expected", [
    ("presented_as_correct", "contradicted", "contradicted"),
    ("presented_as_wrong", "contradicted", "supported"),    # a wrong distractor is the item working
    ("presented_as_wrong", "supported", "distractor_supported"),  # a true part need not make it right
    ("presented_as_wrong", "not_found", "not_found"),
    ("presented_as_wrong", None, None),
])
def test_item_status_reads_evidence_through_the_claims_role(role, status, expected):
    assert routing.item_status(role, status) == expected


@pytest.mark.parametrize("c,status,expected", [
    (claim(1, "key", "B", "presented_as_correct"), "contradicted", "urgent_physician"),
    (claim(2, "distractor", "A", "presented_as_wrong"), "contradicted", "standard_sme"),
    (claim(3, "distractor", "A", "presented_as_wrong"), "supported", "standard_sme"),
    (claim(4, "key", "D", "presented_as_correct", topic="diagnosis", quote="No therapy is ever indicated"),
     "contradicted", "urgent_physician"),                    # the keyed answer is always high-risk
    (claim(9, "rationale", None, "presented_as_correct", topic="diagnosis", quote="No therapy is ever indicated"),
     "contradicted", "standard_sme"),
    (claim(8, "key", "B", "presented_as_correct", topic="diagnosis"), "contradicted", "urgent_physician"),
    (claim(5, "stem", None, "presented_as_correct", topic="diagnosis"), "not_found", "content_specialist"),
    (claim(6, "key", "B", "presented_as_correct", topic="immunization"), "conflicting", "urgent_physician"),
    (claim(7, "key", "B", "presented_as_correct", topic="diagnosis"), "supported", "standard_sme"),
])
def test_rubric_routes_by_role_aware_status(c, status, expected):
    assert routing.route_claim(c, judged(c, status), []).route == expected


def test_supported_distractor_says_why():
    c = claim(3, "distractor", "C", "presented_as_wrong", topic="treatment")
    routed = routing.route_claim(c, judged(c, "supported"), [])
    assert routed.item_status == "distractor_supported"
    assert any("could also be correct" in r for r in routed.reasons)


def test_code_severity_routes_urgent_even_when_the_judge_failed():
    review = item_bank_service.get_item("ITEM-002")
    doses = dose_check.check_item(review)
    key = claim(1, "key", "B", "presented_as_correct", topic="treatment")
    routed = routing.route_claim(key, judged(key, None, outcome="failed"),
                                 [f for f in doses if f.part == "key"])
    assert routed.route == "urgent_physician" and routed.severity == 4 and routed.evidence_status is None
    assert any("judge failed" in r for r in routed.reasons)
    assert any("tenfold_overdose" in r for r in routed.reasons)


def test_item_risk_is_the_worst_claim_not_a_sum_and_unrated_is_none():
    it = item_bank_service.get_item("ITEM-002")
    doses = dose_check.check_item(it)
    claims = [claim(1, "key", "B", "presented_as_correct"),
              claim(2, "distractor", "A", "presented_as_wrong", quote="6 mg twice daily"),
              claim(3, "rationale", None, "presented_as_correct", quote="600 mg twice daily")]
    cs = ClaimSet(item_id="ITEM-002", item_version=1, status="ok", claims=claims)
    review = routing.review_item(it, cs, [judged(c, "contradicted") for c in claims], doses, [])
    assert review.risk == 4 and review.route == "urgent_physician"  # two severity-4 claims, still 4

    plain = item_bank_service.get_item("ITEM-004")
    c = claim(1, "key", "A", "presented_as_correct", topic="diagnosis")
    cs = ClaimSet(item_id="ITEM-004", item_version=1, status="ok", claims=[c])
    review = routing.review_item(plain, cs, [judged(c, "supported")], [], [])
    assert review.risk is None and review.route == "standard_sme"  # not rated is not "safe"


def test_failed_extraction_still_routes_on_code_findings():
    it = item_bank_service.get_item("ITEM-005")
    cs = ClaimSet(item_id="ITEM-005", item_version=1, status="failed", problems=["extraction call failed"])
    review = routing.review_item(it, cs, [], dose_check.check_item(it), [])
    assert review.route == "urgent_physician" and review.risk == 4
    assert any("unclaimed code finding in key" in r for r in review.reasons)
    assert any("claim extraction failed" in r for r in review.reasons)


def test_retired_reference_routes_the_item_to_a_person():
    it = item_bank_service.get_item("ITEM-003")
    cs = ClaimSet(item_id="ITEM-003", item_version=1, status="ok")
    review = routing.review_item(it, cs, [], [], reference_check.check_item(it))
    assert review.route == "standard_sme" and "retired LIB-003; superseded by LIB-004" in review.reasons[0]


def test_code_checks_never_read_ground_truth():
    from pathlib import Path
    src = Path(__file__).resolve().parent.parent / "src" / "checks"
    for path in src.glob("*.py"):
        assert "expected_findings" not in path.read_text(encoding="utf-8"), path
