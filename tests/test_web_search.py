"""Tavily step: query guard, trusted-domain search, currency flags and the library sweep.

All offline: a fake Tavily client stands in for the service. Done-when: no item wording leaves
in a query, only trusted domains are searched, a web page never changes a status, every
currency flag is checked word for word and routes the claim to a person, and the sweep only
creates curator tasks.
"""

import json

import pytest

from checks import routing
from checks.citation_check import build_judgement
from checks.query_guard import query_problems
from fakes import FakeAnthropic, claude_response, claude_tool_use
from pipelines import pipeline_item_review, pipeline_library_currency
from schemas.claim_schema import Claim
from services import item_bank_service, library_service, web_search_service
from tools.library_tools import ToolSession
from utils.usage_tracker import UsageTracker

AAP_URL = "https://publications.aap.org/pediatrics/article/zorvamycin-2027"
AAP_TEXT = ("Updated 2027 guidance. Zorvamycin for synthetic otitis is now dosed at 15 mg/kg/day divided "
            "twice daily. Earlier recommendations are withdrawn.")
NEW_DOSE = "Zorvamycin for synthetic otitis is now dosed at 15 mg/kg/day divided twice daily."
LIB001_DOSE = "Zorvamycin for synthetic otitis is dosed at 10 mg/kg/day divided twice daily."


class FakeTavily:
    def __init__(self, results=None, error=None):
        self.results = results if results is not None else [
            {"url": AAP_URL, "title": "Zorvamycin update", "content": "snippet", "raw_content": AAP_TEXT,
             "published_date": "2027-01-15"},
            {"url": "https://randomblog.example.com/zorvamycin", "title": "Blog", "content": "blog text"}]
        self.error, self.calls = error, []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"results": self.results}


@pytest.fixture
def web(set_config, tmp_path):
    """Web search on, with a key, snapshots in tmp, and a fake Tavily client."""
    set_config({"Tavily": {"ApiKey": "tvly-test"},
                "WebSearch": {"Enabled": True, "SnapshotDirectory": str(tmp_path / "snapshots"),
                              "TrustedDomains": ["aap.org", "cdc.gov"]},
                "Pipeline": {"MaxWorkers": 1}})
    fake = FakeTavily()
    web_search_service.set_client(fake)
    yield fake
    web_search_service.set_client(None)


def make_claim():
    return Claim(id="ITEM-002-v1-C01", item_id="ITEM-002", item_version=1, part="key", option="B",
                 role="presented_as_correct", topic="dosing",
                 proposition="Zorvamycin 10 mg/kg/day treats synthetic otitis.", quote="10 mg/kg/day")


def judge_answer(status="supported", flags=()):
    return {"status": status, "citations": [{"doc_id": "LIB-001", "quote": LIB001_DOSE}], "explanation": "e",
            "currency_flags": [{"url": u, "quote": q, "note": "dose changed"} for u, q in flags]}


SEARCH_LIB = ("tu_1", "search_library", {"query": "zorvamycin otitis dose", "drug": "zorvamycin",
                                         "include_retired": False})
SEARCH_WEB = ("tu_2", "search_web", {"query": "zorvamycin otitis dosing children"})


# --- the query guard: what may leave ABP --------------------------------------------------

STEM = "A 12-kg boy has synthetic otitis with fever and ear pain for two days. Which of the following is best?"


@pytest.mark.parametrize("query,why", [
    ("zorvamycin otitis dose children", None),
    ("zorvamycin dose " + " ".join(["word"] * 12), "use at most 12"),
    ("which of the following zorvamycin dose", "exam wording"),
    ("zorvamycin option B dose", "names an answer option"),
    ("boy has synthetic otitis with fever and ear pain", "copies 6 or more consecutive words"),
])
def test_query_guard(query, why):
    problems = query_problems(query, [STEM])
    assert (not problems) if why is None else any(why in p for p in problems)


def test_a_rejected_query_is_never_sent_and_the_judge_is_told_why(web):
    session = ToolSession("claim_judge", guard_texts=[STEM])
    result = session.execute("search_web", {"query": "which of the following treats synthetic otitis"})
    assert result["isError"] and result["errorCategory"] == "validation" and "not sent" in result["message"]
    assert web.calls == [] and session.trace[0]["sent"] is False


# --- the search service ---------------------------------------------------------------------

def test_search_is_restricted_to_trusted_domains_and_saves_each_page(web):
    session = ToolSession("claim_judge")
    result = session.execute("search_web", {"query": "zorvamycin otitis dosing"})
    assert web.calls[0]["include_domains"] == ["aap.org", "cdc.gov"]
    assert [r["url"] for r in result["results"]] == [AAP_URL]  # the blog is dropped by our own check
    assert "_pages" not in result and "sha256" not in result["results"][0]  # model sees text, not internals
    page = session.web_pages[AAP_URL]
    assert web_search_service.load_snapshot(page["sha256"]) == AAP_TEXT
    assert session.trace[0]["sent"] and session.trace[0]["urls"] == [AAP_URL]


def test_web_search_is_off_unless_enabled(set_config):
    assert "search_web" not in [d["name"] for d in ToolSession("claim_judge").definitions()]
    set_config({"WebSearch": {"Enabled": True}, "Tavily": {"ApiKey": "tvly-x"}})
    assert "search_web" in [d["name"] for d in ToolSession("claim_judge").definitions()]
    assert ToolSession("reviewer_a").definitions() == []


@pytest.mark.parametrize("key", [None, "", "XXXX"])
def test_enabled_without_a_key_aborts_and_never_uses_the_environment(set_config, monkeypatch, key):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-from-environment")
    set_config({"WebSearch": {"Enabled": True}, **({"Tavily": {"ApiKey": key}} if key is not None else {})})
    with pytest.raises(web_search_service.WebSearchConfigError):
        web_search_service.check_config()
    with pytest.raises(web_search_service.WebSearchConfigError):
        pipeline_item_review.judge_claims([make_claim()], UsageTracker(), client=object())


def test_the_real_client_gets_the_key_from_config(set_config):
    set_config({"Tavily": {"ApiKey": "tvly-from-config"}})
    web_search_service.set_client(None)
    try:
        assert web_search_service.get_client().api_key == "tvly-from-config"
    finally:
        web_search_service.set_client(None)


def test_a_tavily_error_is_a_structured_tool_error(web):
    web.error = RuntimeError("rate limited")
    result = ToolSession("claim_judge").execute("search_web", {"query": "zorvamycin dosing"})
    assert result["isError"] and result["errorCategory"] == "internal" and result["isRetryable"]


# --- currency flags ----------------------------------------------------------------------

def session_with_page(web):
    session = ToolSession("claim_judge")
    session.execute("search_library", SEARCH_LIB[2])
    session.execute("search_web", {"query": "zorvamycin otitis dosing"})
    return session


def test_a_checked_flag_keeps_the_status_but_needs_review(web):
    s = session_with_page(web)
    j = build_judgement(make_claim(), judge_answer("supported", [(AAP_URL, NEW_DOSE)]), s.seen_doc_ids,
                        web_pages=s.web_pages)
    assert j.status == "supported" and j.outcome == "needs_review"
    assert j.currency_flags[0].ok and j.currency_flags[0].sha256 == s.web_pages[AAP_URL]["sha256"]
    assert any("newer or conflicting guidance may exist" in p for p in j.problems)


@pytest.mark.parametrize("url,quote,why", [
    ("https://publications.aap.org/other", NEW_DOSE, "never returned"),
    (AAP_URL, "Zorvamycin is now dosed at 20 mg/kg/day.", "not in the page word for word"),
])
def test_an_unchecked_flag_is_still_shown_and_needs_review(web, url, quote, why):
    s = session_with_page(web)
    j = build_judgement(make_claim(), judge_answer("supported", [(url, quote)]), s.seen_doc_ids,
                        web_pages=s.web_pages)
    assert j.outcome == "needs_review" and not j.currency_flags[0].ok and why in j.currency_flags[0].reason


def test_no_flag_leaves_a_verified_judgement_verified(web):
    s = session_with_page(web)
    j = build_judgement(make_claim(), judge_answer(), s.seen_doc_ids, web_pages=s.web_pages)
    assert j.outcome == "verified" and j.currency_flags == []


def test_end_to_end_the_judge_searches_the_web_and_its_flag_routes_the_claim(web):
    item = item_bank_service.get_item("ITEM-002")
    client = FakeAnthropic(claude_tool_use(SEARCH_LIB, SEARCH_WEB),
                           claude_response(json.dumps(judge_answer("supported", [(AAP_URL, NEW_DOSE)]))))
    [j] = pipeline_item_review.judge_claims([make_claim()], UsageTracker(), client, item=item)
    assert [t["tool"] for t in j.tool_calls] == ["search_library", "search_web"] and j.currency_flags[0].ok
    routed = routing.route_claim(make_claim(), j, [])
    assert routed.route == "standard_sme"  # a dose is high-risk, but web evidence alone is capped at SME (rubric, after the 7d pilot)
    assert any(r.startswith("high-risk:") for r in routed.reasons)
    assert any(AAP_URL in r for r in routed.reasons)


def test_a_flag_on_a_low_risk_claim_goes_to_an_sme(web):
    low = Claim(id="ITEM-004-v1-C01", item_id="ITEM-004", item_version=1, part="rationale", option=None, role="presented_as_correct",
                topic="diagnosis", proposition="Bilious emesis needs surgical evaluation.", quote="surgical evaluation")
    s = session_with_page(web)
    j = build_judgement(low, judge_answer("supported", [(AAP_URL, NEW_DOSE)]), s.seen_doc_ids, web_pages=s.web_pages)
    assert routing.route_claim(low, j, []).route == "standard_sme"


# --- the library currency sweep ------------------------------------------------------------

def with_issuer(monkeypatch, domains: dict):
    lib = library_service.load_library()
    docs = [d.model_copy(update={"issuer_domain": domains.get(d.id)}) for d in lib.documents]
    patched = lib.model_copy(update={"documents": docs})
    monkeypatch.setattr(library_service, "load_library", lambda: patched)


def test_sweep_makes_curator_tasks_and_never_edits_the_library(web, monkeypatch):
    with_issuer(monkeypatch, {"LIB-001": "aap.org", "LIB-002": "fda.gov"})
    before = library_service.load_library().model_dump_json()
    tasks = {t.doc_id: t for t in pipeline_library_currency.sweep(["LIB-001", "LIB-002", "LIB-005"])}
    assert tasks["LIB-001"].outcome == "candidates" and tasks["LIB-001"].candidates[0].url == AAP_URL
    assert web.calls[0]["include_domains"] == ["aap.org"] and web.calls[0]["start_date"] == "2024-03-01"
    assert tasks["LIB-002"].outcome == "skipped" and "not in WebSearch:TrustedDomains" in tasks["LIB-002"].reason
    assert tasks["LIB-005"].outcome == "skipped" and "no issuer_domain" in tasks["LIB-005"].reason
    assert len(web.calls) == 1 and library_service.load_library().model_dump_json() == before


def test_sweep_none_found_is_not_called_current_and_a_failure_is_recorded(web, monkeypatch):
    with_issuer(monkeypatch, {"LIB-001": "aap.org", "LIB-009": "aap.org"})
    web.results = []
    [t] = pipeline_library_currency.sweep(["LIB-001"])
    assert t.outcome == "none_found" and "not proof" in t.reason
    web.error = RuntimeError("timeout")
    [t] = pipeline_library_currency.sweep(["LIB-009"])
    assert t.outcome == "failed" and "timeout" in t.reason


def test_sweep_skips_retired_documents_and_rejects_unknown_ids(web):
    assert "LIB-003" not in {t.doc_id for t in pipeline_library_currency.sweep()}
    with pytest.raises(ValueError):
        pipeline_library_currency.sweep(["LIB-003"])


# --- a required web check on high-risk claims ------------------------------------------------

LOW_RISK = Claim(id="ITEM-004-v1-C01", item_id="ITEM-004", item_version=1, part="rationale", option=None,
                 role="presented_as_correct", topic="diagnosis",
                 proposition="Bilious emesis needs surgical evaluation.", quote="surgical evaluation")


def run_judge(claim, *turns, answer=None):
    """Run the judge on fake turns; return the judgement and the first user message it was sent."""
    client = FakeAnthropic(*[claude_tool_use(*t) for t in turns],
                           claude_response(json.dumps(answer or judge_answer())))
    [j] = pipeline_item_review.judge_claims([claim], UsageTracker(), client)
    return j, client.calls[0]["messages"][0]["content"]


def test_a_high_risk_claim_is_told_the_web_check_is_required(web):
    assert pipeline_item_review.web_check(make_claim()) == "required"  # a dose, and the keyed answer
    assert pipeline_item_review.web_check(LOW_RISK) == "optional"
    _, sent = run_judge(make_claim(), (SEARCH_LIB, SEARCH_WEB))
    assert '"web_check": "required"' in sent


def test_a_high_risk_claim_with_no_web_search_needs_review(web):
    j, _ = run_judge(make_claim(), (SEARCH_LIB,))
    assert j.status == "supported" and j.outcome == "needs_review"
    assert any("web currency not checked on a high-risk claim: the judge did not call search_web" in p
               for p in j.problems)
    routed = routing.route_claim(make_claim(), j, [])
    assert any("web currency not checked" in r for r in routed.reasons)


def test_a_high_risk_claim_whose_search_was_sent_is_verified(web):
    j, _ = run_judge(make_claim(), (SEARCH_LIB, SEARCH_WEB))
    assert j.outcome == "verified" and j.problems == []


def test_a_search_that_found_nothing_still_counts_as_checked(web):
    web.results = []
    j, _ = run_judge(make_claim(), (SEARCH_LIB, SEARCH_WEB))
    assert j.outcome == "verified"


@pytest.mark.parametrize("setup,why", [
    ("rejected", "every search_web query was rejected by the query guard and none was sent"),
    ("error", "every search_web call failed: RuntimeError: rate limited"),
])
def test_a_rejected_or_failed_search_is_not_a_check(web, setup, why):
    query = {"query": "which of the following zorvamycin dose"} if setup == "rejected" else SEARCH_WEB[2]
    if setup == "error":
        web.error = RuntimeError("rate limited")
    j, _ = run_judge(make_claim(), (SEARCH_LIB, ("tu_2", "search_web", query)))
    assert j.outcome == "needs_review" and any(why in p for p in j.problems)


def test_a_low_risk_claim_may_skip_the_web(web):
    j, _ = run_judge(LOW_RISK, (("tu_1", "search_library", {"query": "bilious emesis"}),),
                     answer={"status": "not_found", "citations": [], "explanation": "e", "currency_flags": []})
    assert j.outcome == "verified"


def test_no_requirement_when_web_search_is_off_or_the_rubric_switch_is_off(set_config, monkeypatch):
    assert pipeline_item_review.web_check(make_claim()) is None
    j, sent = run_judge(make_claim(), (SEARCH_LIB,))
    assert j.outcome == "verified" and "web_check" not in sent
    set_config({"WebSearch": {"Enabled": True}, "Tavily": {"ApiKey": "tvly-x"}})
    from services import rubric_service
    rubric = rubric_service.load_rubric()
    patched = {**rubric, "web_search": {**rubric["web_search"], "require_check_on_high_risk": False}}
    monkeypatch.setattr(rubric_service, "load_rubric", lambda: patched)
    assert pipeline_item_review.web_check(make_claim()) == "optional"
