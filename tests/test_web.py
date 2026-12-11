"""Reviewer web UI: shows the stored record, records only checked decisions, and leaks nothing."""

import json
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import main_harm_review_web
from api import app, web
from services import decision_service

REVIEW = "11111111-1111-1111-1111-111111111111"
DECISION = "33333333-3333-3333-3333-333333333333"
WHEN = datetime(2026, 12, 7, 15, 30)


def detail(**review):
    item = {"id": "ITEM-002", "version": 1, "category": "x", "stem": "A child <script>alert(1)</script> has a fever.",
            "options": {"A": "acetaminophen", "B": "zorvamycin 100 mg/kg"}, "key": "B", "rationale": "because",
            "references": ["DOC-1"]}
    r = dict(ItemReviewId=REVIEW, RunId="run-1", ItemId="ITEM-002", ItemVersion=1, ItemSha256="i" * 64,
             ItemJson=json.dumps(item), Route="urgent_physician", Risk=4, ReasonsJson='["key dose tenfold"]',
             LibraryVersion="lib-1", ClaimSetStatus="ok", ClaimCount=1, JudgedCount=1, UncheckedCount=0,
             FailedStepCount=2, HarmfulDistractorCount=0, ReviewJson='{"route": "urgent_physician"}',
             ReviewSha256="r" * 64, ReviewedAtUtc=WHEN)
    r.update(review)
    claim = dict(ClaimId="ITEM-002-v1-C05", Part="key", OptionLetter="B", Role="presented_as_correct", Kind="assertion",
                 Topic="dose", Proposition="zorvamycin 100 mg/kg", Quote="100 mg/kg", Judged=True, UncheckedReason=None,
                 JudgementOutcome="verified", EvidenceStatus="contradicted", ItemStatus="incorrect", Severity=4,
                 Route="urgent_physician", ReasonsJson='["dose"]', HighRiskSignalsJson="[]",
                 ReviewerSeveritiesJson='{"reviewer_a": 4, "reviewer_b": null}', ReviewerGap=None,
                 ReviewersAgree=None, JudgeExplanation="library says 10 mg/kg", CitationsJson='[{"doc": "DOC-1"}]',
                 CurrencyFlagsJson="[]", JudgeProblemsJson="[]", ToolCallsJson="[]")
    finding = dict(FindingId=8, FindingType="reviewer_report", Source="reviewer_b", Outcome="failed", Part=None,
                   OptionLetter=None, Severity=None, Summary="504 from proxy", DetailJson=None)
    earlier = dict(DecisionId=DECISION, ClaimId=None, FindingId=None, Verdict="agree", Action="escalate", Severity=None,
                   DecidedBy="Dr Earlier", DecidedByRole="physician", DecidedAtUtc=WHEN, SupersedesDecisionId=None,
                   Rationale="first look", EvidenceJson=None, ReviewSha256="r" * 64, RecordedByOsUser="u",
                   RecordedByHost="h", RecordedByDbLogin="db", RecordedVia="cli", ClientAddress=None)
    interaction = dict(InteractionId="44444444-4444-4444-4444-444444444444", Kind="model_call", Agent="judge",
                       Provider="Foundry", ServedModel="claude-x", ClaimId="ITEM-002-v1-C05", LoopId=None, Turn=None,
                       StartedAtUtc=WHEN, LatencyMs=1200.0, InputTokens=10, OutputTokens=5, CostUsd=0.001,
                       StopReason="ok", Status="ok", ErrorType=None)
    return {"review": r, "claims": [claim], "findings": [finding], "decisions": [earlier], "run": None, "newer": [],
            "interactions": [interaction]}


@pytest.fixture
def client(monkeypatch):
    calls = {"recorded": []}
    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: detail())
    monkeypatch.setattr(decision_service, "queue", lambda include_decided=False, route=None: [
        dict(ItemReviewId=REVIEW, ItemId="ITEM-002", ItemVersion=1, Route="urgent_physician", Risk=None,
             ReviewedAtUtc=WHEN, ClaimCount=1, FailedStepCount=0, DecisionId=None, Verdict=None, Action=None,
             DecidedBy=None, DecidedAtUtc=None)])

    def record(d, **kw):
        calls["recorded"].append((d, kw))
        return "55555555-5555-5555-5555-555555555555"

    monkeypatch.setattr(decision_service, "record_decision", record)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    c.calls = calls
    return c


def form(**kw):
    base = dict(csrf_token=web.csrf_token(REVIEW), review_sha256="r" * 64, verdict="agree", action="revise_item",
                role="physician", decided_by="Dr Test", rationale="tenfold overdose", severity="4",
                evidence="DOC-1\n\nhttps://example.org/x", claim_id="", finding_id="", supersedes="")
    base.update(kw)
    return base


def test_the_queue_lists_reviews_and_never_calls_an_unrated_item_safe(client):
    page = client.get("/")
    assert page.status_code == 200 and "ITEM-002" in page.text and "not rated" in page.text
    assert "safe" not in page.text.lower()


def test_the_review_page_shows_the_stored_record_with_item_text_escaped(client):
    page = client.get("/reviews/%s" % REVIEW)
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text and "&lt;script&gt;" in page.text
    for expected in ("library says 10 mg/kg", "504 from proxy", "Dr Earlier", "needs a decision by: <b>physician",
                     "/interactions/44444444-4444-4444-4444-444444444444", "r" * 64):
        assert expected in page.text


def test_the_review_page_shows_the_patient_profile_and_whether_distractor_harm_was_rated(client, monkeypatch):
    stored = {"route": "urgent_physician", "distractor_harm_evaluated": False,
              "claim_set": {"patient_profile": [{"field": "age", "value": "9 years", "quote": "9-year-old"},
                                                {"field": "sex", "value": "male", "quote": "boy"}]}}
    d = detail(ReviewJson=json.dumps(stored))
    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: d)
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Patient profile" in page and "<strong>9 years</strong>" in page and "<strong>male</strong>" in page
    assert "wrong answers not" in page and "harmful distractor(s)" not in page


def test_every_page_carries_the_security_headers(client):
    page = client.get("/reviews/%s" % REVIEW)
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"
    assert "script-src 'none'" in page.headers["content-security-policy"]
    assert "access-control-allow-origin" not in page.headers


def test_an_unknown_host_name_is_refused(client):
    assert client.get("/", headers={"host": "evil.example:8765"}).status_code == 400


def test_a_decision_is_recorded_from_the_web_with_what_the_person_saw(client):
    page = client.post("/reviews/%s/decisions" % REVIEW, data=form(), follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].endswith("recorded=55555555-5555-5555-5555-555555555555")
    [(d, kw)] = client.calls["recorded"]
    assert (d.verdict, d.action, d.role, d.severity) == ("agree", "revise_item", "physician", 4)
    assert d.evidence == ["DOC-1", "https://example.org/x"] and d.claim_id is None and d.supersedes is None
    assert kw["via"] == "web" and kw["seen_review_sha256"] == "r" * 64 and kw["client_address"]


def test_a_form_without_a_valid_token_records_nothing(client):
    page = client.post("/reviews/%s/decisions" % REVIEW, data=form(csrf_token="forged"))
    assert page.status_code == 403 and not client.calls["recorded"]
    other = web.csrf_token("22222222-2222-2222-2222-222222222222")
    assert client.post("/reviews/%s/decisions" % REVIEW, data=form(csrf_token=other)).status_code == 403


def test_a_refused_decision_shows_every_problem_and_keeps_what_was_typed(client, monkeypatch):
    def refuse(d, **kw):
        raise decision_service.DecisionRejected(["a review routed urgent_physician needs a decision by: physician",
                                                 "action 'approve' is not one of ..."])

    monkeypatch.setattr(decision_service, "record_decision", refuse)
    page = client.post("/reviews/%s/decisions" % REVIEW, data=form(role="sme", rationale="my words"))
    assert page.status_code == 422 and "Not recorded" in page.text
    assert "needs a decision by: physician" in page.text and "my words" in page.text


def test_blank_rationale_or_name_is_refused_before_the_database(client):
    page = client.post("/reviews/%s/decisions" % REVIEW, data=form(rationale="  ", decided_by=""))
    assert page.status_code == 422 and not client.calls["recorded"]
    assert "a rationale" in page.text and "your name" in page.text


def test_a_database_failure_is_a_page_not_a_traceback(client, monkeypatch):
    import pyodbc

    def down(*a, **kw):
        raise pyodbc.OperationalError("HYT00", "Login timeout expired")

    monkeypatch.setattr(decision_service, "review_detail", down)
    page = client.get("/reviews/%s" % REVIEW)
    assert page.status_code == 503 and "Traceback" not in page.text and "Nothing was recorded" in page.text


def test_a_review_that_is_not_stored_is_404(client, monkeypatch):
    def missing(*a, **kw):
        raise decision_service.ReviewNotFound("no stored review x")

    monkeypatch.setattr(decision_service, "review_detail", missing)
    assert client.get("/reviews/%s" % REVIEW).status_code == 404
    assert client.get("/reviews/not-a-uuid").status_code == 422


def test_the_server_binds_to_this_machine_unless_told_otherwise():
    assert main_harm_review_web.bind_problem("127.0.0.1", False) is None
    assert main_harm_review_web.bind_problem("localhost", False) is None
    assert main_harm_review_web.bind_problem("::1", False) is None
    assert "refusing" in main_harm_review_web.bind_problem("0.0.0.0", False)
    assert main_harm_review_web.bind_problem("0.0.0.0", True) is None


def test_no_page_loads_a_script():
    for path in web.TEMPLATE_DIR.glob("*.html"):
        assert not re.search(r"<script|\son[a-z]+\s*=", path.read_text(encoding="utf-8"), re.I), path.name


def test_the_review_page_lists_the_items_references_and_what_was_fetched(client, monkeypatch):
    review_json = json.dumps({"item_sources": [
        {"seq": 1, "key": "pmid:11111111", "title": "An invented trial", "journal": "J Inv", "year": 2020,
         "citation_text": "Doe J. An invented trial. PMID: 11111111.", "fetch_status": "partial", "text_kind": "abstract",
         "text_sha256": "a" * 64, "publication_types": ["Retracted Publication"], "retrieved_at": "2026-12-08T12:00:00",
         "fetch_problem": "PubMed marks this article as retracted"},
        {"seq": 2, "key": "text:a textbook", "citation_text": "A Textbook <b>2020</b>.", "fetch_status": None}]})
    monkeypatch.setattr(decision_service, "review_detail",
                        lambda rid, with_interactions=False: detail(ReviewJson=review_json))
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Item&#39;s references (2)" in page or "Item's references (2)" in page
    assert "pmid:11111111" in page and "retracted" in page and "not fetched" in page and "aaaaaaaaaaaa" in page
    assert "<b>2020</b>" not in page  # citation text is escaped


def test_a_review_without_fetched_references_says_so(client):
    assert "No fetched references were offered to the judge" in client.get("/reviews/%s" % REVIEW).text


def test_the_review_page_shows_each_case_detail_with_both_verdicts_and_its_breakdown(client, monkeypatch):
    crp = "The serum CRP is 15 mg/dL (normal < 10 mg/dL)."
    stored = {"route": "standard_sme",
              "claim_set": {"claims": [
                  {"id": "ITEM-002-v1-C01", "part": "stem", "kind": "case_detail", "quote": crp, "added_by": ""},
                  {"id": "ITEM-002-v1-C01a", "part": "stem", "kind": "case_detail", "quote": "x",
                   "added_by": "breakdown", "parent_id": "ITEM-002-v1-C01"}]},
              "case_checks": [
                  {"reviewer": "reviewer_a", "model": "m", "outcome": "ok", "verdicts": [
                      {"claim_id": "ITEM-002-v1-C01", "verdict": "inconsistent", "confidence": "high",
                       "reason": "CRP normal is under 1 mg/dL", "values_checked": ["15 mg/dL"]}]},
                  {"reviewer": "reviewer_b", "model": "m", "outcome": "failed", "verdicts": []}],
              "breakdowns": [{"claim_id": "ITEM-002-v1-C01", "rules": ["not_cleared"],
                              "reasons": ["reviewer_a: inconsistent (high confidence)"], "unit_ids": []}]}
    d = detail(ReviewJson=json.dumps(stored))
    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: d)
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Case check (1 stem details)" in page and "CRP normal is under 1 mg/dL" in page
    assert "case check failed" in page and "not_cleared" in page and "no smaller unit" in page


def test_the_review_page_lists_each_point_of_a_teaching_point_with_its_evidence(client, monkeypatch):
    stored = {"route": "urgent_physician", "judgements": [{"claim_id": "ITEM-002-v1-C05", "points": [
        {"point": "dose 10 mg/kg/day", "status": "supported", "problems": [],
         "citations": [{"doc_id": "DOC-1", "quote": "10 mg/kg/day", "ok": True, "reason": ""}]},
        {"point": "maximum 500 mg", "status": "contradicted", "problems": [],
         "citations": [{"doc_id": "DOC-1", "quote": "maximum 250 mg", "ok": True, "reason": ""}]},
        {"point": "for 10 days", "status": "not_found", "problems": [], "citations": []}]}]}
    d = detail(ReviewJson=json.dumps(stored))
    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: d)
    page = client.get("/reviews/%s" % REVIEW).text
    assert "maximum 500 mg" in page and 'class="bad">contradicted' in page and 'DOC-1: "maximum 250 mg"' in page
    assert 'class="warn">not_found' in page


def test_the_review_page_shows_the_web_check_of_unconfirmed_points(client, monkeypatch):
    stored = {"judgements": [{"claim_id": "ITEM-002-v1-C05", "points": [], "web_check": {
        "outcome": "verified", "searched": True, "problems": [], "points": [
            {"point": "normal CRP below 10 mg/dL", "finding": "web_contradicts", "url": "https://www.cdc.gov/x",
             "quote": "upper limit 1 mg/dL", "explanation": "CDC gives 1 mg/dL", "ok": True, "reason": ""},
            {"point": "CRP 15 mg/dL", "finding": "web_silent", "url": "", "quote": "", "explanation": "",
             "ok": True, "reason": ""}]}}]}
    d = detail(ReviewJson=json.dumps(stored))
    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: d)
    page = client.get("/reviews/%s" % REVIEW).text
    assert "Web check" in page and 'class="bad">contradicts' in page and 'class="warn">nothing found' in page
    assert 'href="https://www.cdc.gov/x"' in page and '"upper limit 1 mg/dL"' in page
