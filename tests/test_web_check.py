"""Step 3: points the library could not confirm are looked up on trusted websites.

Web pages are uncurated: a checked contradiction is a concern, a confirmation is shown but clears
nothing, and the evidence status never changes.
"""

import json

import pytest

from agents import harm_reviewer_agent, web_check_agent
from checks import routing, web_check
from fakes import FakeAnthropic, claude_response, claude_tool_use
from pipelines import pipeline_item_review
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import ClaimJudgement, PointJudgement
from services import item_bank_service, web_search_service
from utils.usage_tracker import UsageTracker

CDC_URL = "https://www.cdc.gov/labs/pediatric-reference-values.html"
CDC_TEXT = ("Pediatric reference values. C-reactive protein: the upper limit of normal in children is "
            "1 mg/dL (10 mg/L). Values above 10 mg/dL suggest bacterial infection or systemic inflammation.")
POINT_RANGE = "The stated normal CRP value is less than 10 mg/dL."
POINT_VALUE = "Serum CRP is 15 mg/dL."
CONTRADICTS = "the upper limit of normal in children is 1 mg/dL (10 mg/L)."


class FakeTavily:
    def __init__(self):
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return {"results": [{"url": CDC_URL, "title": "Pediatric reference values", "content": "snippet",
                             "raw_content": CDC_TEXT, "published_date": "2026-03-01"}]}


@pytest.fixture
def web(set_config, tmp_path):
    set_config({"Tavily": {"ApiKey": "tvly-test"},
                "WebSearch": {"Enabled": True, "SnapshotDirectory": str(tmp_path / "snapshots"),
                              "TrustedDomains": ["cdc.gov", "nih.gov"]},
                "Pipeline": {"MaxWorkers": 1}})
    fake = FakeTavily()
    web_search_service.set_client(fake)
    yield fake
    web_search_service.set_client(None)


def crp_claim(kind="case_detail"):
    return Claim(id="ITEM-002-v1-C09", item_id="ITEM-002", item_version=1, part="stem", option=None,
                 role="presented_as_correct", kind=kind, topic="diagnosis",
                 proposition="The CRP is 15 mg/dL with a stated normal below 10 mg/dL.",
                 quote="The serum C-reactive protein concentration is 15 mg/dL (normal < 10 mg/dL).")


def judgement(status="not_found", points=(("Serum CRP is 15 mg/dL.", "not_found"), (POINT_RANGE, "not_found")),
              outcome="verified"):
    return ClaimJudgement(claim_id=crp_claim().id, item_id="ITEM-002", outcome=outcome, status=status,
                          points=[PointJudgement(point=p, status=s) for p, s in points])


def answer(*points, explanation="overall"):
    return claude_response(json.dumps({"points": [
        {"point": p, "finding": f, "url": u, "quote": q, "explanation": "e"} for p, f, u, q in points],
        "explanation": explanation}))


SEARCH = ("t1", "search_web", {"query": "C-reactive protein normal range children"})


def run(client, j=None, claim=None):
    claim = claim or crp_claim()
    item = item_bank_service.get_item("ITEM-002")
    [out] = pipeline_item_review.check_on_web_all([claim], [j or judgement()], UsageTracker(), client, item=item)
    return claim, out


# --- which points go to the web ------------------------------------------------------------------

def test_only_points_not_found_on_unconfirmed_claims_are_checked():
    assert web_check.points_to_check(crp_claim(), judgement()) == [POINT_VALUE, POINT_RANGE]
    partly = judgement("partly_supported", ((POINT_VALUE, "supported"), (POINT_RANGE, "not_found")))
    assert web_check.points_to_check(crp_claim(), partly) == [POINT_RANGE]
    for j in (judgement("supported", ((POINT_VALUE, "supported"),)), judgement("contradicted"),
              judgement(None, (), outcome="failed")):
        assert web_check.points_to_check(crp_claim(), j) == []
    assert web_check.points_to_check(crp_claim("answer_choice"), judgement()) == []
    no_points = judgement(points=())
    assert web_check.points_to_check(crp_claim(), no_points) == [crp_claim().proposition]


def test_nothing_runs_when_web_search_or_the_check_is_off(set_config):
    client = FakeAnthropic()
    set_config({"WebSearch": {"Enabled": False}})
    assert run(client)[1].web_check is None
    set_config({"WebSearch": {"Enabled": True, "CheckUnconfirmed": False}, "Tavily": {"ApiKey": "tvly-x"}})
    assert run(client)[1].web_check is None and client.calls == []


# --- the agent and the code check ----------------------------------------------------------------

def test_a_checked_contradiction_routes_to_an_sme_and_keeps_the_status(web):
    client = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_silent", "", ""), (POINT_RANGE, "web_contradicts", CDC_URL, CONTRADICTS)))
    claim, j = run(client)
    first = client.calls[0]
    assert [t["name"] for t in first["tools"]] == ["search_web"]  # its one tool
    assert "options" not in first["messages"][0]["content"] and "rationale" not in first["messages"][0]["content"]
    assert j.status == "not_found" and j.web_check.outcome == "verified"
    [p] = j.web_check.contradicted()
    assert p.ok and p.sha256 and p.url == CDC_URL
    routed = routing.route_claim(claim, j, [])
    assert routed.route == "standard_sme" and routed.reasons[0] == "web check: a trusted site contradicts a point"
    assert any("nothing found on trusted sites" in r for r in routed.reasons)


def test_the_harm_list_and_the_reviewers_see_the_contradiction(web):
    client = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_silent", "", ""), (POINT_RANGE, "web_contradicts", CDC_URL, CONTRADICTS)))
    claim, j = run(client)
    item = item_bank_service.get_item("ITEM-002")
    review = routing.review_item(item, ClaimSet(item_id="ITEM-002", item_version=1, status="ok", claims=[claim]),
                                 [j], [], [], [])
    [concern] = [c for c in review.harm_concerns if c.concern_type == "web_contradicted"]
    assert concern.raised_by == ["web check"] and concern.evidence[0].source == CDC_URL
    payload = harm_reviewer_agent.user_message(item, [claim], {claim.id: j}, [])
    view = json.loads(payload.split("<review>", 1)[1].rsplit("</review>", 1)[0])["claims"][0]
    assert view["web_check"] == [{"point": POINT_RANGE, "finding": "web_contradicts", "url": CDC_URL,
                                  "quote": CONTRADICTS}]


def test_a_confirmation_is_shown_but_clears_nothing(web):
    supports = "Values above 10 mg/dL suggest bacterial infection or systemic inflammation."
    client = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_supports", CDC_URL, supports), (POINT_RANGE, "web_silent", "", "")))
    claim, j = run(client)
    assert j.web_check.outcome == "verified" and j.status == "not_found"
    routed = routing.route_claim(claim, j, [])
    assert routed.route == "content_specialist"  # what the library alone gives it
    assert any("supports (uncurated; a person still confirms)" in r for r in routed.reasons)


@pytest.mark.parametrize("url,quote,why", [
    (CDC_URL, "the upper limit of normal in children is 3 mg/dL.", "quote is not in the page word for word"),
    ("https://www.cdc.gov/other-page", CONTRADICTS, "was never returned by the web search"),
])
def test_an_unchecked_web_quote_needs_review_and_goes_to_a_person(web, url, quote, why):
    client = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_silent", "", ""), (POINT_RANGE, "web_contradicts", url, quote)))
    claim, j = run(client)
    assert j.web_check.outcome == "needs_review" and any(why in p for p in j.web_check.problems)
    assert j.web_check.contradicted() == []  # an unchecked contradiction does not route as one...
    routed = routing.route_claim(claim, j, [])
    assert any(r.startswith("web check needs review") for r in routed.reasons)  # ...but a person sees it


def test_unanswered_points_and_findings_without_a_search_need_review(web):
    raw = {"points": [{"point": POINT_RANGE, "finding": "web_contradicts", "url": CDC_URL, "quote": CONTRADICTS,
                       "explanation": "e"}], "explanation": "x"}
    pages = {CDC_URL: {"text": CDC_TEXT, "retrieved": "now", "sha256": "abc"}}
    result = web_check.build_web_check([POINT_VALUE, POINT_RANGE], raw, pages, tool_calls=[])
    assert result.outcome == "needs_review"
    assert "point 1 not answered: %s" % POINT_VALUE in result.problems
    assert "a web finding without any search sent" in result.problems


def test_a_failed_web_check_goes_to_a_person_and_the_review_goes_on(web):
    client = FakeAnthropic(claude_response(stop_reason="refusal"))
    claim, j = run(client)
    assert j.web_check.outcome == "failed" and j.status == "not_found"
    routed = routing.route_claim(claim, j, [])
    assert routed.route != "logged_with_sampled_audit"
    assert any(r.startswith("web check failed") for r in routed.reasons)


def test_the_output_schema_only_allows_the_points_asked_about():
    schema = web_check_agent.output_schema([POINT_VALUE, POINT_RANGE])
    item = schema["properties"]["points"]["items"]
    assert item["properties"]["point"]["enum"] == [POINT_VALUE, POINT_RANGE]
    assert item["additionalProperties"] is False and schema["additionalProperties"] is False


def test_a_fact_about_this_patient_is_not_checkable_and_needs_no_search(web):
    client = FakeAnthropic(answer((POINT_VALUE, "web_not_applicable", "", ""), (POINT_RANGE, "web_silent", "", "")))
    claim, j = run(client)
    assert j.web_check.outcome == "verified" and not j.web_check.searched
    reasons = routing.route_claim(claim, j, []).reasons
    assert 'web: not checkable on the web (a fact about this patient): "%s"' % POINT_VALUE in reasons
    assert 'web: not searched for "%s"' % POINT_RANGE in reasons  # never "nothing found" when it never looked
    bad = web_check.build_web_check([POINT_VALUE], {"points": [{"point": POINT_VALUE, "finding": "web_not_applicable",
                                                                "url": CDC_URL, "quote": "x", "explanation": ""}]}, {})
    assert bad.outcome == "needs_review" and "web_not_applicable must give no url or quote" in bad.problems[0]


def test_a_wrong_answer_is_read_the_other_way_round(web):
    """A trusted page contradicting a wrong answer is what the item intends; one supporting it is the warning."""
    wrong = crp_claim().model_copy(update={"part": "distractor", "option": "B", "role": "presented_as_wrong"})
    contradicted = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_silent", "", ""), (POINT_RANGE, "web_contradicts", CDC_URL, CONTRADICTS)))
    claim, j = run(contradicted, claim=wrong)
    routed = routing.route_claim(claim, j, [])
    assert not any(r.startswith("web check: a trusted site") for r in routed.reasons)
    supports = "Values above 10 mg/dL suggest bacterial infection or systemic inflammation."
    backed = FakeAnthropic(claude_tool_use(SEARCH), answer(
        (POINT_VALUE, "web_supports", CDC_URL, supports), (POINT_RANGE, "web_silent", "", "")))
    claim, j = run(backed, claim=wrong)
    routed = routing.route_claim(claim, j, [])
    assert routed.route == "standard_sme"
    assert routed.reasons[0] == "web check: a trusted site supports a point the item presents as wrong"
