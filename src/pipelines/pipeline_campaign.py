"""The production run: never-revised MOCAPeds questions, one year at a time, newest first.

Why batches and a progress file: a full year is hundreds to thousands of questions, and long runs on
this machine have been stopped part way (low memory). Each finished question is appended to
reports/campaign/<name>/progress.jsonl as soon as the results store has it, and a question already
listed is never reviewed again, so a stopped run resumes where it stopped without paying twice.
Nothing is kept in memory between batches. A cost cap is checked before each batch: a batch that
would go over it is not started.

Plain Python around the normal pipelines (library intake, then pipeline_item_review); every review
is stored whole in the results store, as for review-items. Nothing here judges or routes anything.
"""

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from schemas.campaign_schema import CampaignPlan, CampaignProgress, CampaignQuestion, CampaignSummary
from services import item_bank_service, mocapeds_item_service
from utils.config_loader import config

logger = logging.getLogger(__name__)

DEFAULT_COST_PER_QUESTION = 0.12   # the 7d pilot: $3.10 for 25 questions, $0.82 for 7
MEASURED_AFTER = 10                # priced questions in the progress file before their average is used


def folder(name: str, create: bool = True) -> Path:
    out = config.resolve_path("reports") / "campaign" / name
    if create:
        out.mkdir(parents=True, exist_ok=True)
    return out


def progress(out: Path) -> list[CampaignProgress]:
    path = out / "progress.jsonl"
    if not path.exists():
        return []
    return [CampaignProgress.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def append(out: Path, row: CampaignProgress) -> None:
    with (out / "progress.jsonl").open("a", encoding="utf-8") as f:
        f.write(row.model_dump_json() + "\n")


def cost_per_question(done: list[CampaignProgress]) -> tuple[float, str]:
    priced = [r.cost for r in done if r.cost is not None]
    if len(priced) >= MEASURED_AFTER:
        return sum(priced) / len(priced), "measured: average of %d questions in this campaign" % len(priced)
    value = float(config.get("Campaign:CostPerQuestion", DEFAULT_COST_PER_QUESTION))
    return value, "estimate (Campaign:CostPerQuestion, default from the 7d pilot)"


def plan(name: str, year: int, limit: int | None = None) -> tuple[CampaignPlan, list[CampaignQuestion]]:
    if item_bank_service.source() != "sqlserver":
        raise item_bank_service.ItemSourceError("a campaign needs ItemBank:Source \"sqlserver\" (MOCAPeds)")
    questions = [CampaignQuestion.model_validate(q) for q in mocapeds_item_service.campaign_questions(year)]
    done = progress(folder(name, create=False))  # planning writes nothing
    finished = {r.item_id for r in done}
    todo = [q for q in questions if q.item_id not in finished]
    if limit is not None:
        todo = todo[:limit]
    each, basis = cost_per_question(done)
    return CampaignPlan(name=name, year=year, candidates=len(questions), done=len(finished & {q.item_id for q in questions}),
                        to_review=len(todo), estimated_cost=round(each * len(todo), 2), cost_per_question=round(each, 4),
                        cost_basis=basis), todo


def run(name: str, year: int, tracker, on_review=None, limit: int | None = None, batch_size: int = 20,
        max_cost: float | None = None, intake: bool = True, run_id: str | None = None,
        review_items=None) -> CampaignSummary:
    """Review the year's remaining questions in batches; returns what this run did."""
    if review_items is None:
        from pipelines.pipeline_item_review import review_items
    the_plan, todo = plan(name, year, limit)
    out = folder(name)
    (out / "plan.json").write_text(the_plan.model_dump_json(indent=2), encoding="utf-8")
    summary = CampaignSummary(plan=the_plan)
    start = tracker.total_cost
    for i in range(0, len(todo), max(1, batch_size)):
        batch = todo[i:i + max(1, batch_size)]
        spent = tracker.total_cost - start
        each, _ = cost_per_question(progress(out))
        if max_cost is not None and spent + each * len(batch) > max_cost:
            summary.stopped_for_budget = True
            logger.warning("campaign %s: stopped before a batch of %d: $%.2f spent, cap $%.2f", name, len(batch),
                           spent, max_cost)
            break
        items, unread = mocapeds_item_service.fetch([q.item_id for q in batch])
        for item_id, why in unread:
            logger.error("campaign %s: %s could not be read and was not reviewed: %s", name, item_id, why)
        if intake and items:
            from pipelines import pipeline_library_intake
            pipeline_library_intake.intake(items, run_id=run_id)
        summary.reviewed += _review_batch(out, year, items, tracker, on_review, review_items)
    summary.cost = round(tracker.total_cost - start, 4)
    summary.routes = dict(Counter(r.route for r in progress(out) if r.year == year))
    (out / ("summary-%s.json" % datetime.now().strftime("%Y%m%d-%H%M%S"))).write_text(
        summary.model_dump_json(indent=2), encoding="utf-8")
    return summary


def _review_batch(out: Path, year: int, items, tracker, on_review, review_items) -> int:
    marks = {"cost": tracker.total_cost, "unpriced": tracker.unpriced_calls}

    def finished(item, review):
        stored = on_review(item, review) if on_review is not None else False
        cost, unpriced = tracker.total_cost, tracker.unpriced_calls
        append(out, CampaignProgress(item_id=review.item_id, item_version=review.item_version, year=year,
                                     route=review.route, risk=review.risk, stored=bool(stored),
                                     cost=None if unpriced > marks["unpriced"] else round(cost - marks["cost"], 4),
                                     finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
        marks.update(cost=cost, unpriced=unpriced)

    review_items(items, tracker, on_review=finished)  # the returned reviews are dropped: the store has them
    return len(items)
