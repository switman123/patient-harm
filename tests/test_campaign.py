"""The production campaign: newest first, resumable, cost-capped (invented questions, fake reviews)."""

import pytest

from pipelines import pipeline_campaign
from schemas.claim_schema import ClaimSet
from schemas.item_schema import Item
from schemas.review_schema import ItemReview
from services import item_bank_service, mocapeds_item_service

QUESTIONS = [{"item_id": "MOCAPEDS-%d" % n, "created": "2026-0%d-01" % (9 - n)} for n in range(1, 6)]


class Tracker:
    def __init__(self):
        self.total_cost, self.unpriced_calls = 0.0, 0


def item(item_id):
    return Item(id=item_id, version=1, category="x", stem="s", options={"A": "a", "B": "b"}, key="A", rationale="r")


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    monkeypatch.setattr(item_bank_service, "source", lambda: "sqlserver")
    monkeypatch.setattr(mocapeds_item_service, "campaign_questions", lambda year: list(QUESTIONS))
    monkeypatch.setattr(mocapeds_item_service, "fetch", lambda ids: ([item(i) for i in ids], []))
    monkeypatch.setattr(pipeline_campaign, "folder", lambda name, create=True: tmp_path)
    reviewed = []

    def review_items(items, tracker, on_review=None):
        for it in items:
            tracker.total_cost += 0.10
            reviewed.append(it.id)
            on_review(it, ItemReview(item_id=it.id, item_version=1, route="standard_sme", risk=2, reasons=[],
                                     claim_set=ClaimSet(item_id=it.id, item_version=1, status="ok", claims=[])))
        return []

    return tmp_path, reviewed, review_items


def test_a_campaign_goes_newest_first_and_records_each_question(campaign):
    out, reviewed, review_items = campaign
    summary = pipeline_campaign.run("t", 2026, Tracker(), on_review=lambda i, r: True, batch_size=2, intake=False,
                                    review_items=review_items)
    assert reviewed == ["MOCAPEDS-1", "MOCAPEDS-2", "MOCAPEDS-3", "MOCAPEDS-4", "MOCAPEDS-5"]
    rows = pipeline_campaign.progress(out)
    assert [r.item_id for r in rows] == reviewed and all(r.stored and r.cost == pytest.approx(0.10) for r in rows)
    assert summary.reviewed == 5 and summary.routes == {"standard_sme": 5} and summary.cost == pytest.approx(0.5)


def test_a_stopped_campaign_resumes_without_reviewing_anything_twice(campaign):
    out, reviewed, review_items = campaign
    pipeline_campaign.run("t", 2026, Tracker(), limit=2, intake=False, review_items=review_items)
    pipeline_campaign.run("t", 2026, Tracker(), intake=False, review_items=review_items)
    assert reviewed == ["MOCAPEDS-1", "MOCAPEDS-2", "MOCAPEDS-3", "MOCAPEDS-4", "MOCAPEDS-5"]
    plan, todo = pipeline_campaign.plan("t", 2026)
    assert plan.done == 5 and plan.to_review == 0 and todo == []


def test_a_batch_that_would_go_over_the_cap_is_not_started(campaign):
    out, reviewed, review_items = campaign
    summary = pipeline_campaign.run("t", 2026, Tracker(), batch_size=2, max_cost=0.30, intake=False,
                                    review_items=review_items)
    assert reviewed == ["MOCAPEDS-1", "MOCAPEDS-2"] and summary.stopped_for_budget   # 0.24 + 0.24 > 0.30


def test_an_unstored_review_and_an_unpriced_question_are_recorded_as_such(campaign):
    out, reviewed, review_items = campaign

    def unpriced(items, tracker, on_review=None):
        tracker.unpriced_calls += 1
        return review_items(items, tracker, on_review)

    pipeline_campaign.run("t", 2026, Tracker(), on_review=lambda i, r: False, limit=1, intake=False,
                          review_items=unpriced)
    [row] = pipeline_campaign.progress(out)
    assert row.stored is False and row.cost is None   # never $0: unknown


def test_the_cost_estimate_uses_the_campaigns_own_average_once_it_has_enough(campaign, monkeypatch):
    out, _, review_items = campaign
    plan, _ = pipeline_campaign.plan("t", 2026)
    assert plan.cost_per_question == pipeline_campaign.DEFAULT_COST_PER_QUESTION and "estimate" in plan.cost_basis
    monkeypatch.setattr(pipeline_campaign, "MEASURED_AFTER", 3)
    pipeline_campaign.run("t", 2026, Tracker(), limit=3, intake=False, review_items=review_items)
    plan, _ = pipeline_campaign.plan("t", 2026)
    assert plan.cost_per_question == pytest.approx(0.10) and "measured" in plan.cost_basis
    assert plan.to_review == 2 and plan.estimated_cost == pytest.approx(0.20)


def test_a_campaign_needs_the_mocapeds_item_bank(monkeypatch):
    monkeypatch.setattr(item_bank_service, "source", lambda: "json")
    with pytest.raises(item_bank_service.ItemSourceError):
        pipeline_campaign.plan("t", 2026)
