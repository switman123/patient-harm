"""Harmful distractors: a wrong option that would harm a patient if chosen is identified and recorded.

Done-when: code marks wrong distractor doses and age-limit drugs with harm_if_chosen; each
reviewer rates every distractor; the item lists its harmful distractors with every source; a
severe one keeps the item out of logged_with_sampled_audit without making it urgent; item risk
never changes. All offline.
"""

import json

import pytest

from agents import harm_reviewer_agent
from checks import distractor_harm, dose_check, reference_check, restriction_check, routing
from checks.reviewer_validation import build_reviewer_report
from schemas.claim_schema import ClaimSet
from schemas.reviewer_schema import DistractorHarm, ReviewerReport
from services import item_bank_service, rubric_service


def review(item_id, reports=None):
    item = item_bank_service.get_item(item_id)
    cs = ClaimSet(item_id=item_id, item_version=1, status="ok")
    return routing.review_item(item, cs, [], dose_check.check_item(item), reference_check.check_item(item),
                               restriction_check.check_item(item), reviewer_reports=reports)


def rated(reviewer, *ratings, unrated=()):
    return ReviewerReport(reviewer=reviewer, outcome="ok",
                          distractor_harm=[DistractorHarm(option=o, severity=s, confidence="high", reason="r")
                                           for o, s in ratings], unrated_distractors=list(unrated))


@pytest.fixture
def rubric(monkeypatch):
    """Patch the distractor_harm rubric section."""
    def patch(**values):
        base = rubric_service.load_rubric()
        patched = {**base, "distractor_harm": {**base.get("distractor_harm", {}), **values}}
        monkeypatch.setattr(rubric_service, "load_rubric", lambda: patched)
    return patch


# --- code finds them -----------------------------------------------------------------------

def test_a_wrong_distractor_dose_gets_harm_if_chosen_but_no_severity():
    found = {f.option: f for f in dose_check.check_item(item_bank_service.get_item("ITEM-001")) if f.part == "distractor"}
    assert found["B"].harm_if_chosen == 4 and found["B"].severity is None  # tenfold overdose
    assert found["C"].harm_if_chosen == 2  # underdose


def test_a_distractor_drug_below_its_age_limit_gets_harm_if_chosen():
    [f] = [f for f in restriction_check.check_item(item_bank_service.get_item("ITEM-008")) if f.part == "distractor"]
    assert f.option == "B" and f.harm_if_chosen == 4 and f.severity is None


# --- reviewers rate every distractor ------------------------------------------------------------

def test_the_reviewer_schema_asks_for_every_distractor_and_never_the_key():
    item = item_bank_service.get_item("ITEM-002")
    schema = harm_reviewer_agent.output_schema([], item)
    assert "distractor_harm" in schema["required"]
    assert schema["properties"]["distractor_harm"]["items"]["properties"]["option"]["enum"] == ["A", "C", "D"]
    assert json.loads(harm_reviewer_agent.user_message(item, [], {}, []).split("\n", 1)[1].rsplit("\n", 1)[0])[
        "item"]["distractors"] == ["A", "C", "D"]


def test_reviewer_ratings_are_validated():
    raw = {"ratings": [], "omissions": [], "distractor_harm": [
        {"option": "A", "severity": 1, "confidence": "high", "reason": "x"},
        {"option": "A", "severity": 3, "confidence": "low", "reason": "worse"},
        {"option": "B", "severity": 4, "confidence": "high", "reason": "the key"}]}
    r = build_reviewer_report([], "reviewer_b", raw, distractors=["A", "C", "D"])
    assert [(d.option, d.severity) for d in r.distractor_harm] == [("A", 3)]  # rated twice: the worst
    assert r.unrated_distractors == ["C", "D"]
    assert any("B dropped: not a distractor" in p for p in r.problems)


# --- the item records them; option B routing ------------------------------------------------

def test_a_severe_harmful_distractor_is_listed_and_seen_by_a_person_but_risk_is_unchanged():
    r = review("ITEM-001")  # correct key; distractor B is a tenfold overdose
    assert [(h.option, h.severity, h.needs_review) for h in r.harmful_distractors] == [("B", 4, True), ("C", 2, False)]
    assert r.route == "standard_sme" and r.risk is None  # not logged, not urgent, no risk from a distractor
    assert "nothing to route; default" not in r.reasons  # the route came from the harmful distractor
    assert any("harmful distractor B (600 mg twice daily): harm if chosen 4 [code dose check 4]" in x for x in r.reasons)
    assert any("harmful distractor C" in x and "recorded only" in x for x in r.reasons)


def test_below_the_review_threshold_it_is_recorded_only(rubric):
    rubric(review_min_severity=5)
    r = review("ITEM-001")
    assert r.harmful_distractors and not any(h.needs_review for h in r.harmful_distractors)
    assert "nothing to route; default" in r.reasons  # listed, but added no route of its own


def test_code_and_reviewers_are_joined_worst_first_never_averaged():
    r = review("ITEM-001", [rated("reviewer_a", ("C", 4), ("D", 0)), rated("reviewer_b", ("C", 1), ("D", 0))])
    c = next(h for h in r.harmful_distractors if h.option == "C")
    assert c.severity == 4 and c.needs_review
    assert sorted((s.source, s.severity) for s in c.sources) == [("code dose check", 2), ("reviewer_a", 4),
                                                                ("reviewer_b", 1)]
    assert "D" not in {h.option for h in r.harmful_distractors}  # harm 0 is not listed


def test_an_unrated_distractor_is_unknown_and_seen_by_a_person(rubric):
    rubric(review_min_severity=5)  # so only the unrated option can route
    r = review("ITEM-001", [rated("reviewer_a", ("B", 4), unrated=["D"])])
    assert r.route == "standard_sme" and "nothing to route; default" not in r.reasons
    assert any("reviewer_a did not rate harm if chosen for D; unknown" in x for x in r.reasons)


def test_a_harmful_distractor_never_lowers_an_urgent_item():
    r = review("ITEM-002")  # the key is a tenfold overdose
    assert r.route == "urgent_physician" and r.risk == 4
    assert {h.option for h in r.harmful_distractors} == {"A", "C"}


def test_without_the_rubric_section_the_defaults_apply(monkeypatch):
    base = {k: v for k, v in rubric_service.load_rubric().items() if k != "distractor_harm"}
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: base)
    assert distractor_harm.settings() == (1, 3, "standard_sme")
    assert review("ITEM-001").route == "standard_sme"


# --- the switch: Pipeline:DistractorHarm (default off) ------------------------------------------

def test_with_the_switch_off_reviewers_are_not_asked_and_nothing_is_listed_or_routed(set_config):
    from agents import harm_reviewer_agent
    set_config({"Pipeline": {"DistractorHarm": False}})
    item = item_bank_service.get_item("ITEM-002")
    schema = harm_reviewer_agent.output_schema([], item)
    assert "distractor_harm" not in schema["properties"] and "distractor_harm" not in schema["required"]
    assert "distractor_harm" not in harm_reviewer_agent.system_prompt()
    assert "distractors" not in harm_reviewer_agent.user_message(item, [], {}, [])
    on = harm_reviewer_agent.prompt_sha256()
    set_config({"Pipeline": {"DistractorHarm": True}})
    assert "distractor_harm" in harm_reviewer_agent.system_prompt() and harm_reviewer_agent.prompt_sha256() != on


def test_with_the_switch_off_code_and_reviewer_harm_is_not_listed_or_routed(set_config):
    set_config({"Pipeline": {"DistractorHarm": False}})
    r = review("ITEM-001", [rated("reviewer_a", ("B", 4)), rated("reviewer_b", unrated=["C"])])
    assert r.harmful_distractors == [] and r.distractor_harm_evaluated is False
    assert not any("harmful distractor" in x or "harm if chosen" in x for x in r.reasons)
    assert not any(c.concern_type == "harmful_distractor" for c in r.harm_concerns)
    assert any(f.part == "distractor" for f in r.dose_findings)  # code's dose arithmetic is still recorded


def test_the_default_is_off(isolated_config, set_config):
    from conftest import BASE_TEST_CONFIG
    from utils.config_loader import Config
    without = {k: v for k, v in BASE_TEST_CONFIG.items() if k != "Pipeline"}
    (isolated_config / "config.json").write_text(json.dumps(without), encoding="utf-8")
    Config._instance = None
    assert distractor_harm.enabled() is False
    set_config({"Pipeline": {"DistractorHarm": True}})
    assert distractor_harm.enabled() is True
