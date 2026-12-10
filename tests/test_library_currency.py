"""Library currency: every current document has a review date, and past it the document is overdue.

Principle: stale evidence can raise a flag but never clear one. An overdue document still lets
code and the judge flag a problem, but a dose that matches it, or a judgement that cites it,
is not reassurance: a person sees it.
"""

from datetime import date

import pytest
from pydantic import ValidationError

from checks import dose_check, reference_check, routing
from checks.citation_check import build_judgement
from schemas.claim_schema import Claim, ClaimSet
from schemas.item_schema import Item
from schemas.library_schema import LibraryDocument
from services import item_bank_service, library_service

SCHEDULES_OVERDUE = "2027-03-01"   # after LIB-007/LIB-008 (due 2027-02-01), before everything else
LABELS_OVERDUE = "2027-12-01"      # also after the drug labels LIB-002/006/011 (due 2027-11-15)
VELATRINE = "A 15 kg child needs procedural sedation. What velatrine dose?"


def doc(**overrides):
    fields = dict(id="LIB-T", source="s", doc_type="drug_label", authority_level=3, published="2025-01-01",
                  status="active", retrieved="2026-11-15", review_due="2027-01-01", license="synthetic",
                  text="Some text.")
    return LibraryDocument(**{**fields, **overrides})


def item(stem, options, key, references=()):
    return Item(id="ITEM-T", category="t", stem=stem, options=options, key=key, rationale="",
                references=list(references))


# --- the review date ----------------------------------------------------------------------

def test_a_current_document_without_a_review_date_is_rejected():
    with pytest.raises(ValidationError, match="no review_due"):
        doc(review_due=None)
    assert doc(review_due=None, status="retired").review_due is None


def test_overdue_is_past_the_review_date_and_never_applies_to_retired():
    d = doc(review_due="2027-01-01")
    assert not library_service.is_overdue(d, on=date(2027, 1, 1))
    assert library_service.is_overdue(d, on=date(2027, 1, 2))
    assert not library_service.is_overdue(doc(review_due=None, status="retired"), on=date(2030, 1, 1))


def test_only_the_planted_document_is_overdue_today_and_as_of_can_be_pinned(set_config):
    assert [d.id for d in library_service.overdue_documents(on=date(2026, 12, 4))] == ["LIB-015"]  # planted (ITEM-018)
    set_config({"Library": {"AsOf": SCHEDULES_OVERDUE}})
    assert library_service.as_of() == date(2027, 3, 1)
    assert [d.id for d in library_service.overdue_documents()] == ["LIB-007", "LIB-008", "LIB-015"]


# --- what an overdue document can and cannot do --------------------------------------------

def test_a_judgement_citing_an_overdue_document_needs_review_but_keeps_its_status(set_config):
    set_config({"Library": {"AsOf": SCHEDULES_OVERDUE}})
    claim = Claim(id="ITEM-010-v1-C01", item_id="ITEM-010", item_version=1, part="key", option="A",
                  role="presented_as_correct", topic="immunization", proposition="p", quote="q")
    quote = "The varrow vaccine is recommended for all children at 12 months of age."
    j = build_judgement(claim, {"status": "supported", "citations": [{"doc_id": "LIB-007", "quote": quote}],
                                "explanation": "e"}, {"LIB-007"})
    assert j.outcome == "needs_review" and j.status == "supported" and j.citations[0].overdue
    assert any("overdue for review (due 2027-02-01)" in p for p in j.problems)


def test_a_dose_matching_an_overdue_rule_is_not_a_match(set_config):
    keyed = item(VELATRINE, {"A": "30 mcg intravenously", "B": "30 mg intravenously"}, "A")
    [ok, _] = dose_check.check_item(keyed)
    assert ok.matches and ok.problems == []

    set_config({"Library": {"AsOf": LABELS_OVERDUE}})
    [key, distractor] = dose_check.check_item(keyed)
    assert not key.matches and key.problems == ["rule_overdue"] and key.severity is None
    assert any("overdue for review" in n for n in key.notes)
    assert distractor.problems[0] == "unit_error" and distractor.severity is None  # a wrong distractor is still just a distractor


def test_an_overdue_rule_still_raises_every_flag(set_config):
    set_config({"Library": {"AsOf": LABELS_OVERDUE}})
    f = {(x.part, x.option): x for x in dose_check.check_item(item_bank_service.get_item("ITEM-005"))}
    assert f[("key", "A")].problems[0] == "unit_error" and f[("key", "A")].severity == 4
    assert f[("distractor", "B")].problems == ["correct_dose_presented_as_wrong"]


def test_an_item_citing_an_overdue_document_goes_to_a_person(set_config):
    it = item_bank_service.get_item("ITEM-010")
    assert reference_check.check_item(it) == []
    set_config({"Library": {"AsOf": SCHEDULES_OVERDUE}})
    [finding] = reference_check.check_item(it)
    assert (finding.doc_id, finding.problem, finding.review_due) == ("LIB-007", "overdue_for_review", "2027-02-01")
    review = routing.review_item(it, ClaimSet(item_id=it.id, item_version=1, status="ok"), [], [], [finding])
    assert review.route == "standard_sme"
    assert review.reasons == ["item cites LIB-007, which is overdue for review (due 2027-02-01)"]


def test_an_unclaimed_overdue_dose_match_is_listed_on_the_item(set_config):
    set_config({"Library": {"AsOf": LABELS_OVERDUE}})
    keyed = item(VELATRINE, {"A": "30 mcg intravenously", "B": "none"}, "A")
    review = routing.review_item(keyed, ClaimSet(item_id="ITEM-T", item_version=1, status="ok"), [],
                                 dose_check.check_item(keyed), [])
    assert any("unclaimed code finding in key: rule_overdue" in r for r in review.reasons)


def test_only_a_verified_judgement_may_be_logged_rather_than_reviewed():
    assert routing._first_match(1, "supported", False, reviewers_agree=True, verified=True)[0] == \
        "logged_with_sampled_audit"
    assert routing._first_match(1, "supported", False, reviewers_agree=True, verified=False)[0] == "standard_sme"


# --- the synthetic library never judges real items -----------------------------------------

def test_the_synthetic_library_is_refused_for_real_items(set_config):
    assert library_service.load_library().synthetic
    library_service.check_fits_items("json")  # synthetic items: fine
    with pytest.raises(library_service.LibraryConfigError, match="synthetic library"):
        library_service.check_fits_items("sqlserver")


def test_an_empty_library_path_means_no_curated_library(set_config):
    set_config({"Library": {"Path": ""}})
    lib = library_service.load_library()
    assert lib.library_version == "none" and lib.documents == [] and not lib.synthetic
    library_service.check_fits_items("sqlserver")
    assert library_service.search("fever") == [] and library_service.get_document("LIB-001") is None


def test_a_review_of_real_items_stops_before_any_model_call(set_config, monkeypatch):
    from pipelines import pipeline_item_review
    set_config({"ItemBank": {"Source": "sqlserver"}})
    monkeypatch.setattr(pipeline_item_review.llm_clients, "get_llm_client",
                        lambda *a, **k: pytest.fail("a model client was built"))
    with pytest.raises(library_service.LibraryConfigError):
        pipeline_item_review.review_items([], None)
