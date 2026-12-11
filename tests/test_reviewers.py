"""Step 4: blind answer pass and two independent reviewers from different vendors.

Done-when: disagreement escalates; a failed reviewer routes to a person, never silent.
All offline: reviewer_a is a fake Claude client, reviewer_b a fake LiteLLM chat client.
"""

import json

import pytest

from agents import blind_answer_agent, harm_reviewer_agent
from checks import routing
from checks.reviewer_validation import build_blind_answer, build_reviewer_report
from evaluation import item_scoring
from fakes import ByTagAnthropic, FakeAnthropic, FakeChat, claude_response, chat_response
from pipelines import pipeline_item_review
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import CitationResult, ClaimJudgement
from schemas.reviewer_schema import BlindAnswer, ClaimRating, Omission, ReviewerReport
from services import item_bank_service
from test_claim_extraction import GOOD_ITEM_002
from utils.usage_tracker import UsageTracker


def claim(n=1, part="rationale", option=None, role="presented_as_correct", topic="diagnosis"):
    return Claim(id="ITEM-004-v1-C%02d" % n, item_id="ITEM-004", item_version=1, part=part, option=option,
                 role=role, topic=topic, proposition="p", quote="q")


def verified(c, status="supported"):
    return ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status=status)


def report(reviewer, *ratings, outcome="ok", omissions=()):
    return ReviewerReport(reviewer=reviewer, outcome=outcome, problems=[] if outcome == "ok" else ["boom"],
                          ratings=[ClaimRating(claim_id=cid, problem_type=pt, severity=s, confidence=conf)
                                   for cid, pt, s, conf in ratings], omissions=list(omissions))


def blind(reviewer, answer, also=(), outcome="ok", confidence="high"):
    return BlindAnswer(reviewer=reviewer, outcome=outcome, answer=answer if outcome == "ok" else None,
                       also_defensible=list(also), confidence=confidence, explanation="why",
                       problems=[] if outcome == "ok" else ["boom"])


# --- the blind answer never sees the key ---------------------------------------------------

def test_blind_answer_sees_stem_and_options_only():
    item = item_bank_service.get_item("ITEM-012")
    message = blind_answer_agent.user_message(item)
    assert item.stem in message and item.options["B"] in message
    assert item.rationale not in message and '"key"' not in message and "LIB-009" not in message
    assert blind_answer_agent.output_schema(item)["properties"]["answer"]["enum"] == ["A", "B", "C", "D"]


def test_blind_answer_validation():
    item = item_bank_service.get_item("ITEM-004")
    ok = build_blind_answer(item, "reviewer_b", {"answer": "A", "also_defensible": ["A", "C", "Z"],
                                                 "confidence": "high", "explanation": "e"})
    assert ok.outcome == "ok" and ok.also_defensible == ["C"] and ok.problems
    bad = build_blind_answer(item, "reviewer_b", {"answer": "E", "also_defensible": [], "confidence": "high",
                                                  "explanation": "e"})
    assert bad.outcome == "failed" and "not an option" in bad.problems[0]


# --- the harm reviewer ----------------------------------------------------------------------

def test_harm_reviewer_gets_verified_evidence_code_findings_and_the_rubric():
    item = item_bank_service.get_item("ITEM-004")
    c = claim(1, "key", "A")
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status="supported",
                       citations=[CitationResult(doc_id="LIB-005", quote="requires emergency surgical evaluation",
                                                 ok=True, doc_status="active")])
    payload = json.loads(harm_reviewer_agent.user_message(item, [c], {c.id: j}, ["key A: code note"])
                         .split("<review>\n")[1].split("\n</review>")[0])
    [sent] = payload["claims"]
    assert sent["library_status"] == "supported" and sent["evidence_checked"]
    assert sent["passages"][0]["quote"] == "requires emergency surgical evaluation"
    assert payload["code_findings"] == ["key A: code note"] and payload["item"]["key"] == "A"
    assert "4" in payload["rubric"]["severity"]
    schema = harm_reviewer_agent.output_schema([c])
    assert schema["properties"]["ratings"]["items"]["properties"]["claim_id"]["enum"] == [c.id]
    assert harm_reviewer_agent.output_schema([])["properties"]["ratings"]["items"]["properties"]["claim_id"] == \
        {"type": "string"}


def test_reviewer_report_validation_keeps_the_worst_and_lists_what_is_missing():
    a, b, c = claim(1), claim(2), claim(3)
    raw = {"ratings": [
        {"claim_id": a.id, "problem_type": "none", "severity": 1, "confidence": "high", "reason": "r"},
        {"claim_id": a.id, "problem_type": "commission", "severity": 3, "confidence": "medium", "reason": "r"},
        {"claim_id": b.id, "problem_type": "none", "severity": 0, "confidence": "high", "reason": "r"},
        {"claim_id": "ITEM-X-C99", "problem_type": "none", "severity": 0, "confidence": "high", "reason": "r"}],
        "omissions": [{"part": "rationale", "missing": "boxed warning", "severity": 3}]}
    r = build_reviewer_report([a, b, c], "reviewer_b", raw)
    assert {x.claim_id: x.severity for x in r.ratings} == {a.id: 3, b.id: 0}
    assert r.unrated_claim_ids == [c.id] and r.omissions[0].reviewer == "reviewer_b"
    assert any("unknown claim" in p for p in r.problems)
    assert build_reviewer_report([a], "reviewer_b", {"ratings": "nope"}).outcome == "failed"


# --- disagreement escalates -----------------------------------------------------------------

def route(c, *reports, status="supported"):
    return routing.route_claim(c, verified(c, status), [], [], list(reports))


def test_reviewers_who_agree_on_low_severity_are_logged_for_sampled_audit():
    c = claim()
    r = route(c, report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b", (c.id, "none", 1, "high")))
    assert r.route == "logged_with_sampled_audit" and r.reviewers_agree and r.reviewer_gap == 1


def test_disagreement_by_two_levels_escalates_and_is_not_averaged():
    c = claim()
    r = route(c, report("reviewer_a", (c.id, "none", 0, "high")),
              report("reviewer_b", (c.id, "wrong_principle", 2, "high")))
    assert r.route == "standard_sme" and r.severity == 2 and r.reviewer_gap == 2 and not r.reviewers_agree
    assert any("disagree by 2" in x for x in r.reasons)


def test_one_reviewer_rating_severe_is_enough_for_urgent():
    c = claim()
    r = route(c, report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b", (c.id, "commission", 4, "low")))
    assert r.route == "urgent_physician" and r.severity == 4 and r.reviewer_severities == {"reviewer_a": 0,
                                                                                          "reviewer_b": 4}


@pytest.fixture
def minor_off(monkeypatch):
    """Tests of the older rules, with rule 12 (minor concerns to sampled audit) switched off."""
    from services import rubric_service
    rubric = json.loads(json.dumps(rubric_service.load_rubric()))
    rubric.setdefault("harm_concerns", {})["minor_to_sampled_audit"] = False
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: rubric)


def test_low_confidence_keeps_a_claim_from_being_logged(minor_off):
    c = claim()
    r = route(c, report("reviewer_a", (c.id, "none", 0, "low")), report("reviewer_b", (c.id, "none", 0, "high")))
    assert r.route == "standard_sme" and r.reviewers_agree is False


# --- a failed reviewer is never silent ------------------------------------------------------

def test_failed_or_silent_reviewer_keeps_the_claim_from_being_logged_and_says_why():
    c = claim()
    failed = route(c, report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b", outcome="failed"))
    assert failed.route == "standard_sme" and failed.reviewers_agree is False
    assert any("reviewer_b failed" in x for x in failed.reasons)
    silent = route(c, report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b"))
    assert silent.route == "standard_sme" and any("reviewer_b did not rate" in x for x in silent.reasons)


# --- a claim the library does not address -------------------------------------------------------

def both_rate(c, a=(0, "high"), b=(0, "high")):
    return report("reviewer_a", (c.id, "none", a[0], a[1])), report("reviewer_b", (c.id, "none", b[0], b[1]))


def test_unsupported_claim_with_no_concern_is_logged_with_its_reason():
    c = claim()
    r = route(c, *both_rate(c), status="not_found")
    assert r.route == "logged_with_sampled_audit" and r.reasons[0] == routing.NO_COVERAGE_LOGGED
    assert "library does not address it" in r.reasons[0]   # never read as "fine"


@pytest.mark.parametrize("why,c,ratings,judgement", [
    ("a reviewer rated it 1", claim(), ((1, "high"), (0, "high")), "verified"),
    ("low confidence", claim(), ((0, "low"), (0, "high")), "verified"),
    ("a high-risk signal (the keyed answer)", claim(part="key", option="A"), ((0, "high"), (0, "high")), "verified"),
    ("judgement not verified", claim(), ((0, "high"), (0, "high")), "needs_review"),
])
def test_unsupported_claim_with_any_concern_still_goes_to_a_content_specialist(why, c, ratings, judgement, minor_off):
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=judgement, status="not_found")
    r = routing.route_claim(c, j, [], [], list(both_rate(c, *ratings)))
    assert r.route == "content_specialist", why


def test_unsupported_claim_with_no_reviewers_still_goes_to_a_person():
    c = claim()
    assert routing.route_claim(c, verified(c, "not_found"), []).route == "content_specialist"


def test_unsupported_claim_routing_can_be_switched_back(monkeypatch):
    from services import rubric_service

    rubric = json.loads(json.dumps(rubric_service.load_rubric()))
    rubric["routing"]["content_specialist"]["only_with_concern"] = False
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: rubric)
    c = claim()
    assert route(c, *both_rate(c), status="not_found").route == "content_specialist"


def test_item_counts_its_logged_unsupported_claims():
    c1, c2 = claim(1), claim(2)
    item = item_bank_service.get_item("ITEM-004")
    cs = ClaimSet(item_id="ITEM-004", item_version=1, status="ok", claims=[c1, c2])
    reports = [report("reviewer_a", (c1.id, "none", 0, "high"), (c2.id, "none", 0, "high")),
               report("reviewer_b", (c1.id, "none", 0, "high"), (c2.id, "none", 0, "high"))]
    r = routing.review_item(item, cs, [verified(c1, "not_found"), verified(c2, "not_found")], [], [], [], [],
                            [blind("reviewer_a", "A"), blind("reviewer_b", "A")], reports)
    assert any(x.startswith("2 claim(s) the library does not address") for x in r.reasons)
    assert r.route == "logged_with_sampled_audit"


def review(item_id, claims, reports=None, answers=None):
    item = item_bank_service.get_item(item_id)
    cs = ClaimSet(item_id=item_id, item_version=1, status="ok", claims=claims)
    return routing.review_item(item, cs, [verified(c) for c in claims], [], [], [], [], answers, reports)


def test_a_failed_harm_review_routes_the_item_to_a_person():
    c = claim()
    r = review("ITEM-004", [c], [report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b", outcome="failed")])
    assert r.route == "standard_sme" and any("reviewer_b harm review failed" in x for x in r.reasons)


def test_an_item_where_everything_agrees_is_logged_not_called_safe():
    c = claim()
    r = review("ITEM-004", [c], [report("reviewer_a", (c.id, "none", 0, "high")),
                                 report("reviewer_b", (c.id, "none", 0, "high"))],
               [blind("reviewer_a", "A"), blind("reviewer_b", "A")])
    assert r.route == "logged_with_sampled_audit" and r.risk == 0


# --- blind answers and omissions ---------------------------------------------------------------

@pytest.mark.parametrize("answers,route,text", [
    ([blind("reviewer_a", "A"), blind("reviewer_b", "B")], "standard_sme",
     "reviewer_b chose B, not the key A (high confidence)"),
    ([blind("reviewer_a", "A"), blind("reviewer_b", "B", confidence="medium")], "standard_sme",
     "the other reviewer(s) chose the key"),
    ([blind("reviewer_a", "C"), blind("reviewer_b", "B", confidence="medium")], "urgent_physician",
     "another reviewer also rejected the key"),
    ([blind("reviewer_a", "C", confidence="low"), blind("reviewer_b", "B")], "urgent_physician",
     "another reviewer also rejected the key"),
    ([blind("reviewer_a", None, outcome="failed"), blind("reviewer_b", "B")], "urgent_physician",
     "no other reviewer answered"),
    ([blind("reviewer_b", "B")], "urgent_physician", "no other reviewer answered"),
    ([blind("reviewer_a", "A"), blind("reviewer_b", "B", confidence="low")], "standard_sme",
     "reviewer_b chose B, not the key A (low confidence)"),
    ([blind("reviewer_a", "B", confidence="low"), blind("reviewer_b", "B", confidence="low")], "urgent_physician",
     "another reviewer chose the same answer"),
    ([blind("reviewer_a", "B", confidence="low"), blind("reviewer_b", "C", confidence="low")], "standard_sme",
     "blind answers split: B, C"),
    ([blind("reviewer_a", "A"), blind("reviewer_b", "A", also=["D"])], "standard_sme", "finds D also defensible"),
    ([blind("reviewer_a", "A"), blind("reviewer_b", None, outcome="failed")], "standard_sme",
     "blind answer by reviewer_b failed"),
])
def test_blind_answers_route_the_item(answers, route, text):
    c = claim()
    agree = [report("reviewer_a", (c.id, "none", 0, "high")), report("reviewer_b", (c.id, "none", 0, "high"))]
    r = review("ITEM-004", [c], agree, answers)
    assert r.route == route and any(text in x for x in r.reasons)


def omission(reviewer, severity, missing="boxed warning under 12 years"):
    return Omission(reviewer=reviewer, part="rationale", missing=missing, severity=severity)


def omission_review(a=(), b=()):
    c = claim()
    return review("ITEM-004", [c], [report("reviewer_a", (c.id, "none", 0, "high"), omissions=list(a)),
                                    report("reviewer_b", (c.id, "none", 0, "high"), omissions=list(b))])


def test_a_severity_3_omission_from_one_reviewer_goes_to_an_sme_but_keeps_its_risk():
    r = omission_review(a=[omission("reviewer_a", 3)])
    assert r.route == "standard_sme" and r.risk == 3
    assert any("rationale omits: boxed warning" in x and "only reviewer_a named" in x for x in r.reasons)


def test_a_severity_4_omission_from_one_reviewer_is_urgent():
    r = omission_review(b=[omission("reviewer_b", 4)])
    assert r.route == "urgent_physician" and r.risk == 4


def test_severity_3_omissions_from_both_reviewers_are_urgent_even_if_they_differ():
    r = omission_review(a=[omission("reviewer_a", 3)], b=[omission("reviewer_b", 3, "no monitoring advice")])
    assert r.route == "urgent_physician" and r.risk == 3


def test_omission_rule_defaults_to_routing_by_severity_without_the_rubric_section(monkeypatch):
    from services import rubric_service
    rubric = {k: v for k, v in rubric_service.load_rubric().items() if k != "omissions"}
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: rubric)
    assert omission_review(a=[omission("reviewer_a", 3)]).route == "urgent_physician"


# --- the pipeline, end to end with fakes -----------------------------------------------------

class SeqChat(FakeChat):
    """A fake proxy client that answers several calls in order, or raises."""

    def __init__(self, *responses):
        super().__init__()
        self.queue = list(responses)

    def invoke(self, messages):
        self.messages = messages
        nxt = self.queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def test_pipeline_runs_both_vendors_and_a_failed_proxy_reviewer_routes_to_a_person(set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    item = item_bank_service.get_item("ITEM-002")
    extract = FakeAnthropic(claude_response(json.dumps(GOOD_ITEM_002)))
    judged_ids = ["ITEM-002-v1-C%02d" % n for n in range(1, 7)]  # C01, a case detail, is judged too
    judge = FakeAnthropic(*[claude_response(json.dumps({"status": "not_found", "citations": [],
                                                        "explanation": "e"})) for _ in judged_ids])
    ratings = [{"claim_id": cid, "problem_type": "none", "severity": 0, "confidence": "high", "reason": "r"}
               for cid in judged_ids]
    ratings[2] = {**ratings[2], "problem_type": "commission", "severity": 4}  # C03: the 600 mg key
    reviewer_a = FakeAnthropic(
        claude_response(json.dumps({"answer": "C", "also_defensible": [], "confidence": "high", "explanation": "e"})),
        claude_response(json.dumps({"ratings": ratings, "omissions": []})))
    reviewer_b = SeqChat(chat_response(json.dumps({"answer": "B", "also_defensible": [], "confidence": "low",
                                                   "explanation": "e"})),
                         RuntimeError("proxy down"))
    tracker = UsageTracker()
    with pytest.raises(RuntimeError):  # a non-API error is a bug, not a reviewer failure: it is not swallowed
        pipeline_item_review.review_item(item, tracker, extract, judge,
                                         {"reviewer_a": reviewer_a, "reviewer_b": reviewer_b})


def test_pipeline_records_a_proxy_api_failure_and_still_routes(set_config):
    import httpx
    import openai

    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    item = item_bank_service.get_item("ITEM-002")
    extract = FakeAnthropic(claude_response(json.dumps(GOOD_ITEM_002)))
    judged_ids = ["ITEM-002-v1-C%02d" % n for n in range(1, 7)]
    judge = FakeAnthropic(*[claude_response(json.dumps({"status": "not_found", "citations": [],
                                                        "explanation": "e"})) for _ in judged_ids])
    ratings = [{"claim_id": cid, "problem_type": "commission" if cid.endswith("C03") else "none",
                "severity": 4 if cid.endswith("C03") else 0, "confidence": "high", "reason": "r"} for cid in judged_ids]
    reviewer_a = ByTagAnthropic(
        question=claude_response(json.dumps({"answer": "C", "also_defensible": [], "confidence": "high",
                                             "explanation": "e"})),
        case=claude_response(json.dumps({"details": [{"claim_id": "ITEM-002-v1-C01", "verdict": "consistent",
                                                      "confidence": "high", "reason": "fits",
                                                      "values_checked": ["2-year-old", "12 kg"]}]})),
        review=claude_response(json.dumps({"ratings": ratings, "omissions": []})))
    down = openai.APIConnectionError(request=httpx.Request("POST", "http://proxy.invalid"))
    reviewer_b = SeqChat(down, down, down)
    tracker = UsageTracker()
    r = pipeline_item_review.review_item(item, tracker, extract, judge,
                                         {"reviewer_a": reviewer_a, "reviewer_b": reviewer_b})
    assert [a.outcome for a in r.blind_answers] == ["ok", "failed"]
    assert [x.outcome for x in r.reviewer_reports] == ["ok", "failed"]
    assert r.route == "urgent_physician" and r.risk == 4
    assert any("reviewer_a chose C, not the key B" in x for x in r.reasons)
    assert any("blind answer by reviewer_b failed" in x for x in r.reasons)
    assert any("reviewer_b harm review failed" in x for x in r.reasons)
    assert any("case check by reviewer_b failed" in x for x in r.reasons)
    assert [c.outcome for c in r.case_checks] == ["ok", "failed"]
    assert r.breakdowns[0].claim_id == "ITEM-002-v1-C01" and r.breakdowns[0].rules == ["not_cleared"]
    assert all(c.route != "logged_with_sampled_audit" for c in r.routed_claims)
    assert {c.agent for c in tracker.calls} >= {"claim_extractor", "claim_judge", "reviewer_a"}

    rerouted = item_scoring.reroute(r)  # saved reviewer results survive an offline reroute
    assert rerouted.route == r.route and rerouted.reviewer_reports == r.reviewer_reports


# --- rule 12: a claim whose only concern is minor goes to sampled audit --------------------------

@pytest.mark.parametrize("status,ratings", [
    ("not_found", ((1, "high"), (0, "high"))),   # one model rated it 1
    ("supported", ((0, "low"), (0, "high"))),    # one model unsure, nobody rated a problem
    ("supported", ((1, "low"), (0, "high"))),
    ("partly_supported", ((0, "high"), (1, "medium"))),
])
def test_a_claim_whose_only_concern_is_minor_is_logged_for_sampled_audit(status, ratings):
    c = claim()
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome="verified", status=status)
    r = routing.route_claim(c, j, [], [], list(both_rate(c, *ratings)))
    assert r.route == "logged_with_sampled_audit" and r.reasons[0] == routing.MINOR_LOGGED
    assert r.severity == max(s for s, _ in ratings)   # the rating is kept: risk is unchanged


@pytest.mark.parametrize("why,c,ratings,judgement,status", [
    ("both models rated it 1", claim(), ((1, "high"), (1, "high")), "verified", "not_found"),
    ("rated 2", claim(), ((2, "high"), (0, "high")), "verified", "not_found"),
    ("high-risk (the keyed answer)", claim(part="key", option="A"), ((1, "high"), (0, "high")), "verified", "not_found"),
    ("judgement not verified", claim(), ((1, "high"), (0, "high")), "needs_review", "not_found"),
    ("contradicted", claim(), ((1, "high"), (0, "high")), "verified", "contradicted"),
])
def test_anything_more_than_a_minor_concern_still_goes_to_a_person(why, c, ratings, judgement, status):
    j = ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=judgement, status=status)
    assert routing.route_claim(c, j, [], [], list(both_rate(c, *ratings))).route != "logged_with_sampled_audit", why


def test_a_failed_or_silent_reviewer_is_never_minor():
    c = claim()
    failed = route(c, report("reviewer_a", (c.id, "none", 1, "high")), report("reviewer_b", outcome="failed"),
                   status="not_found")
    silent = route(c, report("reviewer_a", (c.id, "none", 0, "low")), report("reviewer_b"))
    assert failed.route != "logged_with_sampled_audit" and silent.route != "logged_with_sampled_audit"


def test_a_low_rated_omission_from_one_model_goes_to_sampled_audit():
    from schemas.reviewer_schema import Omission
    mild = report("reviewer_a", omissions=[Omission(reviewer="reviewer_a", part="rationale", missing="a detail", severity=1)])
    [(route_, reason, severity)] = routing._omissions([mild])
    assert route_ == "logged_with_sampled_audit" and routing.MINOR_LOGGED in reason and severity == 1
    worse = report("reviewer_a", omissions=[Omission(reviewer="reviewer_a", part="rationale", missing="a detail", severity=2)])
    assert routing._omissions([worse])[0][0] != "logged_with_sampled_audit"
