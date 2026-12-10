"""Step 3b: age restrictions by code, high-risk signals by code, claim kinds with a backstop.

Project principle: when the system is not sure, a person sees it.
"""

import json

import pytest
from pydantic import ValidationError

from agents import claim_judge_agent
from checks import restriction_check, routing
from checks.claim_validation import build_claim_set
from pipelines import pipeline_item_review
from schemas.claim_schema import Claim, ProfileFact
from schemas.item_schema import Item
from schemas.judgement_schema import ClaimJudgement
from schemas.library_schema import LibraryDocument
from services import item_bank_service, rubric_service


def item(stem, options, key, rationale=""):
    return Item(id="ITEM-T", category="t", stem=stem, options=options, key=key, rationale=rationale)


def claim(n=1, part="key", option="A", role="presented_as_correct", topic="treatment", kind="assertion",
          proposition="p", quote="q"):
    return Claim(id="ITEM-T-v1-C%02d" % n, item_id="ITEM-T", item_version=1, part=part, option=option, role=role,
                 kind=kind, topic=topic, proposition=proposition, quote=quote)


# --- age restrictions ---------------------------------------------------------------------

def test_item_007_calmepine_under_12_is_caught_by_code_without_a_dose_rule():
    found = {(f.part, f.option): f for f in restriction_check.check_item(item_bank_service.get_item("ITEM-007"))}
    key = found[("key", "A")]
    assert key.problems == ["below_min_age"] and key.severity == 4 and key.doc_id == "LIB-002"
    assert key.patient_age_months == 72 and key.min_age_months == 144
    assert found[("rationale", None)].severity == 4


def test_restricted_drug_in_a_distractor_question_or_negated_sentence_has_no_severity():
    found = restriction_check.check_item(item(
        "A 6-year-old has a dry cough. Which statement about calmepine is correct?",
        {"A": "Honey", "B": "Calmepine"}, "A", "Calmepine must not be given under 12 years."))
    by_part = {f.part: f for f in found}
    assert all(f.severity is None for f in found)
    assert any("question" in n for n in by_part["stem"].notes)
    assert any("argues against" in n for n in by_part["rationale"].notes)
    assert any("distractor" in n for n in by_part["distractor"].notes)


def test_no_age_means_the_limit_is_visibly_unchecked():
    [f] = restriction_check.check_item(item("A child has a cough.", {"A": "Calmepine", "B": "Honey"}, "A"))
    assert f.problems == ["age_unknown"] and f.patient_age_months is None


def test_old_enough_patient_is_not_flagged():
    assert restriction_check.check_item(item("A 14-year-old has a cough.", {"A": "Calmepine", "B": "x"}, "A")) == []


def test_a_restriction_must_quote_its_document_word_for_word():
    doc = dict(id="LIB-X", source="s", doc_type="label", authority_level=3, published="2025-01-01",
               status="active", retrieved="2026-01-01", review_due="2027-01-01", license="synthetic",
               text="Drug Q must not be given under 2 years.")
    LibraryDocument.model_validate(dict(doc, restrictions=[{"drug": "q", "min_age_months": 24,
                                                           "quote": "must not be given under 2 years"}]))
    with pytest.raises(ValidationError, match="quotes text not in the document"):
        LibraryDocument.model_validate(dict(doc, restrictions=[{"drug": "q", "min_age_months": 24,
                                                               "quote": "never under 3 years"}]))


# --- high-risk signals by code ------------------------------------------------------------

def test_a_drug_claim_is_high_risk_whatever_topic_the_model_gave():
    c = claim(part="rationale", option=None, proposition="For a 6-year-old, Calmepine is an appropriate medication.",
              quote="Calmepine")
    assert routing.high_risk_signals(c) == ["names calmepine"]
    judged = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status="contradicted")
    assert routing.route_claim(c, judged, []).route == "urgent_physician"


@pytest.mark.parametrize("text,signal", [
    ("give 15 mg/kg", "states a dose"),
    ("the varrow vaccine is due", "mentions a vaccine"),
    ("immunizations are up to date", "mentions a vaccine"),
])
def test_dose_and_vaccine_signals(text, signal):
    assert signal in routing.high_risk_signals(claim(topic="other", proposition=text, quote=text))


def test_contradicted_care_routes_urgent():
    """ITEM-008: unsafe sleep stated as background is care the item treats as normal."""
    c = claim(part="stem", option=None, kind="care", topic="safety", proposition="sleeps prone in the parents' bed")
    judged = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status="contradicted")
    routed = routing.route_claim(c, judged, [])
    assert routed.route == "urgent_physician" and "care given to the patient" in routed.high_risk_signals


def test_plain_claim_has_no_signal():
    plain = claim(part="rationale", option=None, topic="diagnosis", proposition="The rash spares the folds.")
    assert routing.high_risk_signals(plain) == []


def test_the_keyed_answer_is_high_risk_whatever_its_topic():
    """ITEM-012: 'reassure and recheck in 48 hours' for a febrile 21-day-old names no drug or dose."""
    key = claim(topic="monitoring", proposition="The temperature should be rechecked in 48 hours.")
    assert routing.high_risk_signals(key) == ["the keyed answer"]
    judged = ClaimJudgement(claim_id=key.id, item_id=key.item_id, outcome="verified", status="contradicted")
    assert routing.route_claim(key, judged, []).route == "urgent_physician"


def test_role_aware_status_can_be_switched_off_by_the_committee(set_config, tmp_path):
    rubric = rubric_service.load_rubric() | {"role_aware_status": False}
    path = tmp_path / "rubric_off.json"
    path.write_text(json.dumps(rubric), encoding="utf-8")
    set_config({"Rubric": {"Path": str(path)}})
    assert routing.item_status("presented_as_wrong", "contradicted") == "contradicted"


# --- claim kinds: teaching points, case details, answer choices ---------------------------

def test_kinds_follow_the_part_and_unsure_means_judged():
    it = item_bank_service.get_item("ITEM-002")
    raw = {"claims": [
        {"part": "stem", "option": "", "kind": "case_detail", "topic": "diagnosis", "proposition": "2 years old",
         "quote": "A 2-year-old child"},
        {"part": "option", "option": "A", "kind": "case_detail", "topic": "dosing", "proposition": "6 mg",
         "quote": "6 mg twice daily"},
        {"part": "stem", "option": "", "kind": "answer_choice", "topic": "diagnosis", "proposition": "2 years old",
         "quote": "A 2-year-old child"},
        {"part": "option", "option": "B", "kind": "answer_choice", "topic": "dosing", "proposition": "the answer",
         "quote": it.options["B"]},
    ], "patient_profile": []}
    claims = build_claim_set(it, raw, rubric_service.claim_topics()).claims
    assert [c.kind for c in claims] == ["case_detail", "assertion", "assertion", "answer_choice"]


def test_case_details_are_judged_and_only_bare_answer_choices_are_skipped():
    details = claim(part="stem", option=None, kind="case_detail", topic="diagnosis",
                    proposition="The patient is 3 years old.", quote="A 3-year-old")
    choice = claim(n=2, part="distractor", option="B", role="presented_as_wrong", kind="answer_choice",
                   proposition="For this patient, the answer is lupus.")
    to_judge, unchecked = pipeline_item_review.select_for_judging([details, choice, claim(n=3)])
    assert [c.id for c in to_judge] == [details.id, "ITEM-T-v1-C03"]
    assert unchecked[0].claim_id == choice.id and "blind answer" in unchecked[0].reason


def test_the_judge_always_gets_the_case_as_context():
    it = item_bank_service.get_item("ITEM-002")
    profile = [ProfileFact(field="age", value="2 years", quote="2-year-old")]
    message = claim_judge_agent.user_message(claim(kind="case_detail"),
                                             context=pipeline_item_review.case_context(it, profile))
    payload = json.loads(message.split("<claim>", 1)[1].rsplit("</claim>", 1)[0])
    assert payload["case_context"] == {"patient_profile": [{"field": "age", "value": "2 years"}], "stem": it.stem}
    assert 'For kind "case_detail"' in claim_judge_agent.system_prompt()


def test_the_patient_profile_is_checked_word_for_word_in_the_stem():
    it = item_bank_service.get_item("ITEM-002")
    raw = {"claims": [{"part": "stem", "option": "", "kind": "case_detail", "topic": "diagnosis",
                       "proposition": "p", "quote": "A 2-year-old child"}],
           "patient_profile": [{"field": "age", "value": "2 years", "quote": "2-year-old"},
                               {"field": "weight", "value": "99 kg", "quote": "weighing 99 kg"},
                               {"field": "age", "value": "two", "quote": "2-year-old"}]}
    cs = build_claim_set(it, raw, rubric_service.claim_topics())
    assert [(f.field, f.value) for f in cs.patient_profile] == [("age", "2 years")]
    assert sorted(r.reason for r in cs.rejected) == ["patient profile: age given twice",
                                                     "patient profile: weight quote is not in the stem word for word"]
    assert cs.status == "needs_review" and "2 patient profile fact(s) rejected" in "; ".join(cs.problems)


def test_judge_sees_the_claim_kind_and_the_care_instruction():
    message = claim_judge_agent.user_message(claim(kind="care"))
    assert '"kind": "care"' in message
    assert 'For kind "care"' in claim_judge_agent.system_prompt()


def test_skipped_claims_are_not_routed_but_stay_on_the_review():
    it = item_bank_service.get_item("ITEM-004")
    details = claim(part="stem", option=None, kind="answer_choice")
    from schemas.claim_schema import ClaimSet
    from schemas.review_schema import UncheckedClaim
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="ok", claims=[details])
    review = routing.review_item(it, cs, [], [], [], [], [UncheckedClaim(claim_id=details.id, proposition="p",
                                                                         reason="patient detail")])
    assert review.routed_claims == [] and len(review.unchecked_claims) == 1


# --- doses code cannot check are visible, never skipped -----------------------------------

from checks import dose_check  # noqa: E402


@pytest.mark.parametrize("stem,options,rationale,reason", [
    ("A 12 kg child has a cough. Give quorbex.", {"A": "Quorbex 40 mg twice daily", "B": "none"}, "",
     "no library dose rule"),
    ("A child has synthetic otitis. What zorvamycin regimen?", {"A": "60 mg twice daily", "B": "none"}, "",
     "without a weight"),
    ("A 20 kg child has synthetic otitis with fever and pain. Zorvamycin and drenoxil are options.",
     {"A": "Rest", "B": "none"}, "Zorvamycin 100 mg and drenoxil 300 mg are both given.", "several drugs"),
])
def test_unchecked_doses_are_recorded(stem, options, rationale, reason):
    found = dose_check.check_item(item(stem, options, "A", rationale))
    unchecked = [f for f in found if "not_checked" in f.problems]
    assert unchecked and any(reason in n for f in unchecked for n in f.notes)
    assert all(f.severity is None for f in unchecked)


def test_unchecked_dose_in_a_distractor_is_not_recorded():
    found = dose_check.check_item(item("A 12 kg child has a cough.", {"A": "Rest", "B": "Quorbex 40 mg"}, "A"))
    assert found == []


def test_unclaimed_unchecked_dose_shows_on_the_item():
    from schemas.claim_schema import ClaimSet
    it = item("A 12 kg child has a cough.", {"A": "Quorbex 40 mg twice daily", "B": "Rest"}, "A")
    cs = ClaimSet(item_id="ITEM-T", item_version=1, status="failed", problems=["x"])
    review = routing.review_item(it, cs, [], dose_check.check_item(it), [])
    assert any("not_checked" in r for r in review.reasons)
