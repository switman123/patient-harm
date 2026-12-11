"""Pilot on burned MOCAPeds questions (build step 7d): label, sample, fetch references, review, score.

Plain Python around the normal pipelines: library intake fetches each sampled question's own
references, pipeline_item_review reviews it (and the results store keeps every review, as for
review-items), and evaluation/pilot.py scores the reviews against labels code took from the item
bank. A dry run stops after labelling and sampling: no model call, no fetch.
"""

import json
import logging
from collections import Counter
from datetime import datetime
from pathlib import Path

from evaluation import pilot
from schemas.pilot_schema import PilotLabel, PilotReport
from schemas.review_schema import ItemReview
from services import item_bank_service, mocapeds_item_service
from utils.config_loader import config

logger = logging.getLogger(__name__)


def build_labels() -> tuple[list[PilotLabel], list[tuple[str, str]]]:
    """A label for every test-set question and every control question; (labels, skipped)."""
    if item_bank_service.source() != "sqlserver":
        raise item_bank_service.ItemSourceError("the pilot needs ItemBank:Source \"sqlserver\" (MOCAPeds)")
    records = mocapeds_item_service.revision_records()
    test = [r for r in records if r["state"] in (2, 3)]
    wanted = [r["item_id"] for r in test] + [r["successor_id"] for r in test if r["successor_id"]]
    items, skipped = mocapeds_item_service.fetch(list(dict.fromkeys(wanted)))
    by_id = {i.id: i for i in items}
    labels = [pilot.label(r, by_id.get(r["item_id"]), by_id.get(r["successor_id"]) if r["successor_id"] else None)
              for r in test if r["item_id"] in by_id]
    labels += [pilot.label(r, None, None) for r in records if pilot.is_control(r)]
    test_ids = {r["item_id"] for r in test}
    return labels, [s for s in skipped if s[0] in test_ids]


def output_dir() -> Path:
    out = config.resolve_path("reports") / "pilot" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    return out


def write(out: Path, name: str, data) -> None:
    (out / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def reusable(folder: Path | None, wanted: set[str]) -> list[dict]:
    """Saved reviews from an earlier pilot folder for questions in this sample: they are not reviewed
    again (same model output, no second bill)."""
    if folder is None:
        return []
    saved = json.loads((folder / "reviews.json").read_text(encoding="utf-8"))
    return [r for r in saved if r["item_id"] in wanted]


def run(per_group: int, seed: int, groups: tuple[str, ...], tracker=None, on_review=None, dry_run: bool = False,
        intake: bool = True, run_id: str | None = None, controls: int | None = None,
        reuse: Path | None = None) -> tuple[PilotReport | None, Path, dict]:
    """Returns (report or None for a dry run, output folder, group sizes)."""
    labels, skipped = build_labels()
    sizes = dict(Counter(x.group for x in labels))
    chosen = pilot.sample(labels, per_group, seed, groups, controls)
    reused = reusable(reuse, {x.item_id for x in chosen})
    done = {r["item_id"] for r in reused}
    out = output_dir()
    write(out, "sample.json", {"seed": seed, "per_group": per_group, "controls": controls, "group_sizes": sizes,
                               "control_years": "matched to the other groups' sample",
                               "reused_from": str(reuse) if reuse else None, "reused": sorted(done),
                               "skipped_unmappable": skipped, "labels": [x.model_dump() for x in chosen]})
    if dry_run:
        return None, out, sizes
    items, unread = mocapeds_item_service.fetch([x.item_id for x in chosen if x.item_id not in done])
    if intake and items:
        from pipelines import pipeline_library_intake
        pipeline_library_intake.intake(items, run_id=run_id)
    from pipelines import pipeline_item_review
    new = pipeline_item_review.review_items(items, tracker, on_review=on_review) if items else []
    reviews = [ItemReview.model_validate(r) for r in reused] + new
    write(out, "reviews.json", [r.model_dump(mode="json") for r in reviews])
    report = pilot.score(reviews, chosen, seed, skipped=skipped + unread)
    write(out, "report.json", report.model_dump(mode="json"))
    return report, out, sizes


def rescore(folder: Path, reroute: bool = False) -> PilotReport:
    """Score a saved pilot run again (no model call), e.g. after a scoring change. With `reroute`, the
    saved model output is routed again by the current code checks and rubric first."""
    sample = json.loads((folder / "sample.json").read_text(encoding="utf-8"))
    labels = [PilotLabel.model_validate(x) for x in sample["labels"]]
    reviews = [ItemReview.model_validate(r) for r in json.loads((folder / "reviews.json").read_text(encoding="utf-8"))]
    if reroute:
        from evaluation import item_scoring
        reviews = [item_scoring.reroute(r) for r in reviews]
    return pilot.score(reviews, labels, sample["seed"], skipped=[tuple(s) for s in sample["skipped_unmappable"]])
