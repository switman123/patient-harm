"""One list of possible harms per item: where, why, who raised it, and what supports it.

The list is built by code from the finished review. Evidence is labelled by what backs it and is
never upgraded: a reviewer's reasoning is "model judgement only", a library quote that failed the
word-for-word check is not verified. All offline, synthetic items only.
"""

import json

from checks import dose_check, harm_concerns, routing
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import CitationResult, ClaimJudgement
from schemas.reviewer_schema import DistractorHarm, Omission
from services import item_bank_service
from test_reviewers import blind, report
from test_web import REVIEW, detail
from test_web import client  # noqa: F401  (fixture)


def claim(n, part, option, quote, role="presented_as_correct", topic="treatment"):
    return Claim(id="ITEM-004-v1-C%02d" % n, item_id="ITEM-004", item_version=1, part=part, option=option,
                 role=role, topic=topic, proposition="proposition %d" % n, quote=quote)


def review(claims, judgements, reports=None, answers=None, item_id="ITEM-004", doses=None):
    item = item_bank_service.get_item(item_id)
    cs = ClaimSet(item_id=item_id, item_version=1, status="ok", claims=claims)
    return item, routing.review_item(item, cs, judgements, doses or [], [], [], [], answers, reports)


def judged(c, status, *citations, outcome="verified"):
    return ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=outcome, status=status,
                          explanation="the judge's explanation", citations=list(citations))


def all_agree(*claims):
    return [report(slot, *[(c.id, "none", 0, "high") for c in claims]) for slot in ("reviewer_a", "reviewer_b")]


def test_a_contradicted_claim_with_a_verified_library_passage_is_the_strongest_evidence():
    c = claim(1, "rationale", None, "rest is enough")
    cite = CitationResult(doc_id="LIB-001", quote="rest alone is not enough", ok=True, doc_status="active",
                          curation_status="curated")
    _, r = review([c], [judged(c, "contradicted", cite)], all_agree(c))
    concern = next(x for x in r.harm_concerns if x.claim_id == c.id)
    assert concern.concern_type == "contradicted_fact" and concern.strength == "verified_library_passage"
    assert concern.part == "rationale" and concern.item_text == "rest is enough"
    assert concern.evidence[0].quote == "rest alone is not enough" and concern.evidence[0].verified
    assert "claim judge" in concern.raised_by and "the judge's explanation" in concern.why[0]


def test_evidence_is_never_upgraded():
    c1, c2 = claim(1, "rationale", None, "x"), claim(2, "rationale", None, "y")
    uncurated = CitationResult(doc_id="pmid:1", quote="q", ok=True, curation_status="uncurated", authority_level=6)
    failed = CitationResult(doc_id="LIB-001", quote="not in the document", ok=False, reason="quote not found")
    _, r = review([c1, c2], [judged(c1, "contradicted", uncurated), judged(c2, "contradicted", failed)],
                  all_agree(c1, c2))
    by_claim = {x.claim_id: x for x in r.harm_concerns}
    assert by_claim[c1.id].strength == "uncurated_source"
    assert by_claim[c2.id].strength == "model_judgement_only" and not by_claim[c2.id].evidence[0].verified


def test_a_reviewer_rating_says_it_is_model_judgement_only():
    c = claim(1, "key", "A", "give drug X")
    reports = [report("reviewer_a", (c.id, "commission", 3, "high")), report("reviewer_b", (c.id, "none", 0, "high"))]
    _, r = review([c], [judged(c, "not_found")], reports)
    concern = r.harm_concerns[0]
    assert concern.concern_type == "reviewer_rating" and concern.severity == 3 and concern.raised_by == ["reviewer_a"]
    assert concern.strength == "model_judgement_only"
    assert concern.evidence[0].kind == "model_judgement" and "no source" in concern.evidence[0].note


def test_a_code_dose_finding_is_a_code_calculation():
    item = item_bank_service.get_item("ITEM-002")
    doses = dose_check.check_item(item)
    key = Claim(id="ITEM-002-v1-C01", item_id="ITEM-002", item_version=1, part="key", option=item.key,
                role="presented_as_correct", topic="treatment", proposition="the keyed dose", quote="dose")
    _, r = review([key], [judged(key, "not_found")], all_agree(key), item_id="ITEM-002", doses=doses)
    concern = next(x for x in r.harm_concerns if x.concern_type == "dose")
    assert concern.strength == "code_calculation" and concern.severity == 4
    assert concern.evidence[0].verified and "expected" in concern.evidence[0].note
    assert concern.raised_by[0] == "code dose check"


def test_a_possible_wrong_key_comes_first_with_both_answers():
    c = claim(1, "rationale", None, "x")
    item, r = review([c], [judged(c, "supported")], all_agree(c),
                     [blind("reviewer_a", "B"), blind("reviewer_b", "B")])
    first = r.harm_concerns[0]
    assert first.concern_type == "possible_wrong_key" and first.option == item.key
    assert first.item_text == item.options[item.key] and first.raised_by == ["reviewer_a", "reviewer_b"]
    assert first.strength == "model_judgement_only"


def test_omissions_and_harmful_distractors_are_listed_and_distractors_never_count_toward_risk():
    c = claim(1, "rationale", None, "x")
    a = report("reviewer_a", (c.id, "none", 0, "high"),
               omissions=[Omission(reviewer="reviewer_a", part="rationale", missing="a red flag", severity=2)])
    a.distractor_harm = [DistractorHarm(option="C", severity=3, confidence="high", reason="would delay care")]
    _, r = review([c], [judged(c, "supported")], [a, all_agree(c)[1]])
    omission = next(x for x in r.harm_concerns if x.concern_type == "omission")
    assert omission.part == "rationale" and "a red flag" in omission.what and omission.severity == 2
    distractor = next(x for x in r.harm_concerns if x.concern_type == "harmful_distractor")
    assert distractor.option == "C" and not distractor.counts_toward_risk


def test_nothing_raised_means_an_empty_list():
    c = claim(1, "rationale", None, "x")
    _, r = review([c], [judged(c, "supported")], all_agree(c), [blind("reviewer_a", "A"), blind("reviewer_b", "A")])
    assert r.harm_concerns == []


def test_the_review_page_shows_possible_harm_with_its_evidence(client, monkeypatch):  # noqa: F811
    from services import decision_service

    stored = {"harm_concerns": [{
        "concern_type": "possible_wrong_key", "part": "key", "option": "B", "item_text": "zorvamycin 100 mg/kg",
        "what": "the keyed answer may be wrong", "why": ["reviewer_a chose A"], "severity": None,
        "counts_toward_risk": True, "raised_by": ["reviewer_a"], "strength": "model_judgement_only",
        "evidence": [{"kind": "model_judgement", "source": "reviewer_a (claude-x)", "quote": "", "verified": False,
                      "note": "from the model's own knowledge"}]}]}
    monkeypatch.setattr(decision_service, "review_detail",
                        lambda rid, with_interactions=False: detail(ReviewJson=json.dumps(stored)))
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Possible harm (1)" in page and "possible wrong key" in page and "model judgement only" in page
    assert "Rebuilt by code" not in page


def test_an_older_review_without_the_list_says_nothing_is_not_safe(client):  # noqa: F811
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Possible harm (0)" in page and "not a finding that the item is safe" in page


def hc(kind="reviewer_rating", severity=1, raised_by=("reviewer_a",), strength="model_judgement_only"):
    from schemas.review_schema import HarmConcern
    return HarmConcern(concern_type=kind, part="stem", what="w", severity=severity, raised_by=list(raised_by),
                       strength=strength)


def test_a_minor_concern_is_one_models_own_low_rated_view():
    assert harm_concerns.is_minor(hc(severity=0)) and harm_concerns.is_minor(hc(kind="omission", severity=1))
    assert not harm_concerns.is_minor(hc(severity=2))                                  # rated higher
    assert not harm_concerns.is_minor(hc(raised_by=("reviewer_a", "reviewer_b")))       # two models agree
    assert not harm_concerns.is_minor(hc(strength="uncurated_source"))                 # a source backs it
    assert not harm_concerns.is_minor(hc(kind="possible_wrong_key", severity=None))    # unrated: never minor
    assert harm_concerns.is_minor(hc(severity=2), max_severity=2)


def test_the_rubric_sets_how_low_is_minor(monkeypatch):
    from services import rubric_service
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: {"harm_concerns": {"minor_max_severity": 0}})
    assert harm_concerns.is_minor(hc(severity=0)) and not harm_concerns.is_minor(hc(severity=1))


def test_the_page_lists_minor_concerns_apart(client, monkeypatch):  # noqa: F811
    from services import decision_service

    minor = hc(severity=1).model_dump()
    del minor["minor"]  # stored before the mark existed: the page works it out
    minor["what"] = "a mild worry"
    stored = {"harm_concerns": [hc(severity=3).model_dump(), minor]}
    monkeypatch.setattr(decision_service, "review_detail",
                        lambda rid, with_interactions=False: detail(ReviewJson=json.dumps(stored)))
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Possible harm (1, plus 1 minor)" in page and "Minor (1)" in page
    assert page.index("Minor (1)") < page.index("a mild worry")
