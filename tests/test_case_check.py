"""Step 2b: the stem case check and the fixed rules that decide what is broken down."""

import json

import pytest

from agents import case_check_agent
from checks import case_check, routing
from schemas.case_check_schema import CaseCheck, CaseDetailVerdict
from schemas.claim_schema import Claim, ClaimSet, ProfileFact
from schemas.item_schema import Item
from services import rubric_service
from test_reviewers import minor_off  # noqa: F401  (fixture)

STEM = ("A 9-year-old boy has had fever for 3 weeks. A complete blood count shows a hemoglobin concentration of "
        "9.7 g/dL, leukocyte count 19,000/mm^3, and platelet count 800,000/mm^3. The serum C-reactive protein "
        "concentration is 15 mg/dL (normal < 10 mg/dL). He appears very ill.")
CBC = ("A complete blood count shows a hemoglobin concentration of 9.7 g/dL, leukocyte count 19,000/mm^3, "
       "and platelet count 800,000/mm^3.")
CRP = "The serum C-reactive protein concentration is 15 mg/dL (normal < 10 mg/dL)."


def item(stem=STEM, item_id="ITEM-T"):
    return Item(id=item_id, version=1, category="x", stem=stem, options={"A": "a", "B": "b"}, key="A",
                rationale="r")


def detail(n, quote, kind="case_detail"):
    return Claim(id="ITEM-T-v1-C%02d" % n, item_id="ITEM-T", item_version=1, part="stem", option=None,
                 role="presented_as_correct", kind=kind, topic="other", proposition=quote, quote=quote)


def verdict(claim, v="consistent", confidence="high", values=None):
    return CaseDetailVerdict(claim_id=claim.id, verdict=v, confidence=confidence, reason="why",
                             values_checked=case_check.numbers(claim.quote) if values is None else values)


def checked(reviewer, *verdicts, outcome="ok"):
    return CaseCheck(reviewer=reviewer, model="m", outcome=outcome, verdicts=list(verdicts))


@pytest.fixture
def no_audit(monkeypatch):
    monkeypatch.setattr(case_check, "audit_sampled", lambda item_id, percent=None: False)


# --- reading the stem ----------------------------------------------------------------------

def test_numbers_are_read_as_written_and_exponents_are_not_numbers():
    assert case_check.numbers(CBC) == ["9.7", "19,000", "800,000"]


def test_a_value_keeps_its_units_and_its_range_when_a_detail_is_split():
    assert case_check._units(CBC) == ["A complete blood count shows a hemoglobin concentration of 9.7 g/dL",
                                      "leukocyte count 19,000/mm^3", "platelet count 800,000/mm^3"]
    assert case_check._units(CRP) == []  # one value with its range: nothing smaller to split
    assert case_check._units("He appears very ill. He feels better later.") == ["He appears very ill.",
                                                                                "He feels better later."]
    for unit in case_check._units(CBC):
        assert unit in CBC  # every unit is an exact span, so its quote is checked like any other


def test_a_dose_is_high_risk_but_a_lab_unit_is_not():
    assert case_check.high_risk("given 15 mg/kg of ceftriaxone") == ["states a dose"]
    assert case_check.high_risk("amoxicillin 500 mg twice daily") == ["states a dose"]
    assert case_check.high_risk("CRP 15 mg/dL, hemoglobin 9.7 g/dL") == []
    assert case_check.high_risk("received the MMR vaccine") == ["mentions a vaccine"]


def test_the_audit_sample_is_fixed_by_the_item_id():
    ids = ["MOCAPEDS-%d" % n for n in range(400)]
    picked = [i for i in ids if case_check.audit_sampled(i, 10)]
    assert picked == [i for i in ids if case_check.audit_sampled(i, 10)]  # same items every time
    assert 20 <= len(picked) <= 60
    assert not any(case_check.audit_sampled(i, 0) for i in ids) and all(case_check.audit_sampled(i, 100) for i in ids)


# --- coverage: a value no claim quotes gets its own claim -------------------------------------

def test_a_stem_value_no_claim_quotes_is_added_by_code():
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="ok", claims=[detail(1, CBC), detail(2, "He appears very ill.")])
    out = case_check.add_coverage_claims(item(), cs)
    added = [c for c in out.claims if c.added_by == "coverage"]
    assert [c.quote for c in added] == ["A 9-year-old boy has had fever for 3 weeks.", CRP]
    assert [c.id for c in added] == ["ITEM-T-v1-C03", "ITEM-T-v1-C04"] and all(c.kind == "case_detail" for c in added)
    assert "2 stem sentence(s) with values no claim quoted" in out.problems[0]


def test_nothing_is_added_when_every_value_is_quoted():
    claims = [detail(1, "A 9-year-old boy has had fever for 3 weeks."), detail(2, CBC), detail(3, CRP)]
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="ok", claims=claims)
    assert case_check.add_coverage_claims(item(), cs) is cs


# --- the model output is checked by code ----------------------------------------------------------

def test_case_check_output_is_validated():
    cbc, crp = detail(1, CBC), detail(2, CRP)
    raw = {"details": [
        {"claim_id": cbc.id, "verdict": "consistent", "confidence": "high", "reason": "r",
         "values_checked": ["9.7 g/dL", "made up 42"]},
        {"claim_id": "ITEM-T-v1-C99", "verdict": "inconsistent", "confidence": "high", "reason": "r",
         "values_checked": []},
        {"claim_id": cbc.id, "verdict": "inconsistent", "confidence": "high", "reason": "r", "values_checked": []}]}
    c = case_check.build_case_check([cbc, crp], "reviewer_a", raw, "m")
    assert c.outcome == "ok" and [v.values_checked for v in c.verdicts] == [["9.7 g/dL"]]
    assert c.unrated_claim_ids == [crp.id]
    assert any("C99 dropped" in p for p in c.problems) and any("rated twice" in p for p in c.problems)
    assert any("values not in the detail dropped" in p for p in c.problems)
    assert case_check.build_case_check([cbc], "reviewer_a", {"oops": 1}).outcome == "failed"


def test_the_model_never_sees_the_options_key_or_rationale():
    it = item()
    message = case_check_agent.user_message(it, [detail(1, CRP)], [ProfileFact(field="age", value="9 years",
                                                                              quote="9-year-old")])
    payload = json.loads(message.split("<case>", 1)[1].rsplit("</case>", 1)[0])
    assert set(payload) == {"patient_profile", "stem", "case_details"}
    assert payload["case_details"] == [{"claim_id": "ITEM-T-v1-C01", "text": CRP}]
    schema = case_check_agent.output_schema([detail(1, CRP)])
    assert schema["properties"]["details"]["items"]["properties"]["claim_id"]["enum"] == ["ITEM-T-v1-C01"]


# --- the fixed rules ------------------------------------------------------------------------------

def test_a_detail_both_models_clear_is_not_broken_down(no_audit):
    cbc = detail(1, CBC)
    units, done = case_check.break_down(item(), [cbc], [checked("reviewer_a", verdict(cbc)),
                                                         checked("reviewer_b", verdict(cbc))])
    assert units == [] and done == []


@pytest.mark.parametrize("a,b,rule,why", [
    (dict(v="unsure"), {}, "not_cleared", "reviewer_a: unsure"),
    (dict(v="inconsistent"), {}, "not_cleared", "reviewer_a: inconsistent"),
    (dict(confidence="low"), {}, "not_cleared", "consistent, low confidence"),
    (dict(v="unsure"), dict(v="consistent"), "not_cleared", "the models disagree"),
    (dict(values=["9.7"]), {}, "coverage", "reviewer_a did not list 19,000, 800,000"),
])
def test_a_detail_not_cleared_is_split_into_units_with_the_rule_recorded(no_audit, a, b, rule, why):
    cbc = detail(1, CBC)
    units, [done] = case_check.break_down(item(), [cbc], [checked("reviewer_a", verdict(cbc, **a)),
                                                           checked("reviewer_b", verdict(cbc, **b))])
    assert rule in done.rules and any(why in r for r in done.reasons)
    assert [u.id for u in units] == ["ITEM-T-v1-C01a", "ITEM-T-v1-C01b", "ITEM-T-v1-C01c"] == done.unit_ids
    assert all(u.parent_id == cbc.id and u.added_by == "breakdown" and u.kind == "case_detail" for u in units)


def test_a_failed_or_missing_case_check_never_clears_anything(no_audit):
    cbc = detail(1, CBC)
    _, [failed] = case_check.break_down(item(), [cbc], [checked("reviewer_a", verdict(cbc)),
                                                        checked("reviewer_b", outcome="failed")])
    assert "reviewer_b case check failed" in failed.reasons
    _, [none] = case_check.break_down(item(), [cbc], [])
    assert none.rules == ["not_cleared"] and "no case check ran" in none.reasons
    _, [unrated] = case_check.break_down(item(), [cbc], [checked("reviewer_a", verdict(cbc)), checked("reviewer_b")])
    assert "reviewer_b did not rate it" in unrated.reasons


def test_a_dose_in_the_stem_is_always_broken_down(no_audit):
    given = detail(1, "He was given ceftriaxone 50 mg/kg, and acetaminophen 15 mg/kg.", kind="care")
    units, [done] = case_check.break_down(item(), [given], [checked("reviewer_a", verdict(given)),
                                                            checked("reviewer_b", verdict(given))])
    assert done.rules == ["high_risk"] and [u.quote for u in units] == ["He was given ceftriaxone 50 mg/kg",
                                                                         "acetaminophen 15 mg/kg"]


def test_an_audit_item_breaks_down_every_detail_even_when_cleared(monkeypatch):
    patched = {**rubric_service.load_rubric(), "case_check": {"audit_sample_percent": 100}}
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: patched)
    crp, ill = detail(1, CRP), detail(2, "He appears very ill.")
    ok = [checked(r, verdict(crp), verdict(ill)) for r in ("reviewer_a", "reviewer_b")]
    units, done = case_check.break_down(item(), [crp, ill], ok)
    assert [d.rules for d in done] == [["audit"], ["audit"]]
    assert units == [] and [d.unit_ids for d in done] == [[], []]  # nothing smaller: recorded, not split


# --- routing and the harm list --------------------------------------------------------------------

def _review(checks, claims):
    it = item()
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="ok", claims=claims)
    return routing.review_item(it, cs, [], [], [], [], [], case_checks=checks)


def test_an_inconsistent_detail_reaches_a_person_and_is_listed_as_model_judgement_only():
    crp = detail(1, CRP)
    r = _review([checked("reviewer_a", verdict(crp, v="inconsistent")), checked("reviewer_b", verdict(crp))], [crp])
    assert r.route == "standard_sme"
    assert any("case check: reviewer_a says C01 is inconsistent (high confidence)" in x for x in r.reasons)
    [concern] = [c for c in r.harm_concerns if c.concern_type == "case_inconsistency"]
    assert concern.item_text == CRP and concern.raised_by == ["reviewer_a"]
    assert concern.strength == "model_judgement_only" and concern.claim_id == crp.id


def test_a_failed_case_check_routes_to_the_default():
    crp = detail(1, CRP)
    r = _review([checked("reviewer_a", outcome="failed")], [crp])
    assert r.route == rubric_service.load_rubric()["default_route"]
    assert any("case check by reviewer_a failed" in x for x in r.reasons)


def test_a_lab_value_is_never_a_dose_in_routing_or_the_dose_check():
    """Live MOCAPEDS run: "15 mg/dL" was read as a 15 mg dose, made the CRP claim high-risk and paged a physician."""
    from checks import dose_check
    crp = detail(1, CRP)
    assert "states a dose" not in routing.high_risk_signals(crp)
    assert dose_check.check_item(item()) == []  # no "9.7 g" or "15 mg" listed as a dose code could not check
    assert "states a dose" in routing.high_risk_signals(detail(2, "He was given 15 mg/kg of acetaminophen."))


# --- low confidence on a cleared case detail ----------------------------------------------------

def _rated(c, a=(0, "low"), b=(0, "high"), outcome_b="ok"):
    from schemas.reviewer_schema import ClaimRating, ReviewerReport
    def rep(name, sev_conf, outcome="ok"):
        ratings = [] if outcome != "ok" else [ClaimRating(claim_id=c.id, problem_type="none", severity=sev_conf[0],
                                                          confidence=sev_conf[1], reason="r")]
        return ReviewerReport(reviewer=name, outcome=outcome, ratings=ratings)
    return [rep("reviewer_a", a), rep("reviewer_b", b, outcome_b)]


def _route(c, reports, checks):
    from schemas.judgement_schema import ClaimJudgement
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status="not_found")
    return routing.route_claim(c, j, [], [], reports, checks)


def test_a_cleared_case_detail_rated_0_is_logged_despite_low_confidence():
    crp = detail(1, CRP)
    both = [checked("reviewer_a", verdict(crp)), checked("reviewer_b", verdict(crp))]
    routed = _route(crp, _rated(crp), both)
    assert routed.route == "logged_with_sampled_audit"
    assert any("low confidence alone is not a concern" in r for r in routed.reasons)


def test_a_broken_down_unit_is_cleared_by_its_parent_detail():
    cbc = detail(1, CBC)
    unit = detail(2, "leukocyte count 19,000/mm^3").model_copy(update={"parent_id": cbc.id, "added_by": "breakdown"})
    both = [checked("reviewer_a", verdict(cbc)), checked("reviewer_b", verdict(cbc))]
    assert _route(unit, _rated(unit), both).route == "logged_with_sampled_audit"


@pytest.mark.parametrize("why", ["case check not consistent", "case check low confidence", "one case check",
                                 "a severity above 0", "a reviewer failed", "not a case detail", "switched off"])
def test_low_confidence_still_counts_otherwise(why, monkeypatch, minor_off):
    crp = detail(1, CRP)
    a_check, b_check = verdict(crp), verdict(crp)
    reports, kind = _rated(crp), "case_detail"
    if why == "case check not consistent":
        b_check = verdict(crp, v="unsure")
    if why == "case check low confidence":
        b_check = verdict(crp, confidence="low")
    checks = [checked("reviewer_a", a_check), checked("reviewer_b", b_check)]
    if why == "one case check":
        checks = checks[:1]
    if why == "a severity above 0":
        reports = _rated(crp, a=(1, "low"))
    if why == "a reviewer failed":
        reports = _rated(crp, outcome_b="failed")
    if why == "not a case detail":
        kind = "assertion"
    if why == "switched off":
        patched = {**rubric_service.load_rubric(), "case_check": {"waive_low_confidence_when_cleared": False}}
        monkeypatch.setattr(rubric_service, "load_rubric", lambda: patched)
    c = crp.model_copy(update={"kind": kind})
    assert _route(c, reports, checks).route != "logged_with_sampled_audit"
