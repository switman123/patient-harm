"""Pilot on burned MOCAPeds questions (build step 7d): labels, sample and scores, all by code.

Why labels by code and not RevisionReason alone: most reasons say only what was edited ("replaced
due to Stem changed"), not why. A replaced question's successor (SuccessorQuestionID) shows which
parts changed, and a few reasons name a key problem ("Wrong keyed", "Two key correct"). Active
questions never revised are the control group: how often the tool raises a concern on a question
nobody changed is the false-alarm baseline every other rate must be read against. Questions are
retired after about a year in use, so the never-revised pool reaches back years; an old question can
be out of date now without ever having been wrong. Controls are therefore drawn to match the creation
years of the other groups' sample, so age is not mistaken for a problem.

A part that changed was edited, not necessarily harmful, so these are first signals. Reviews are
the normal pipeline's; this module only reads them.
"""

import random
import re

from checks import harm_concerns
from schemas.item_schema import Item
from schemas.pilot_schema import PilotGroupScore, PilotItemScore, PilotLabel, PilotReport
from schemas.review_schema import ItemReview

_KEY_WRONG = re.compile(r"wrong(ly)?[ -]?key|mis-?key", re.I)
_TWO_KEYS = re.compile(r"two keys?\b|double[ -]?key|2 correct|two correct", re.I)
_PART_OF = {"stem": "stem", "key": "key", "distractor": "options", "rationale": "rationale"}
GROUPS = ("key_problem", "stem_changed", "options_changed", "rationale_only", "removed", "replaced_unchanged",
          "control")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def changed_parts(old: Item, new: Item) -> list[str]:
    """Which parts of `old` its successor changed. The key changed if its letter or its text did."""
    parts = []
    if _norm(old.stem) != _norm(new.stem):
        parts.append("stem")
    if any(_norm(t) != _norm(new.options.get(letter, "")) for letter, t in old.options.items() if letter != old.key) \
            or set(old.options) != set(new.options):
        parts.append("options")
    if old.key != new.key or _norm(old.options.get(old.key, "")) != _norm(new.options.get(new.key, "")):
        parts.append("key")
    if _norm(old.rationale) != _norm(new.rationale):
        parts.append("rationale")
    return parts


def label(record: dict, old: Item | None, successor: Item | None) -> PilotLabel:
    reasons = record["reasons"]
    text = " | ".join(reasons)
    lab = PilotLabel(item_id=record["item_id"], group="control", state=record["state"],
                     successor_id=record["successor_id"], reasons=reasons,
                     key_wrong=bool(_KEY_WRONG.search(text)), two_keys=bool(_TWO_KEYS.search(text)),
                     created_year=record.get("created_year"))
    if old is not None and successor is not None:
        lab.changed_parts = changed_parts(old, successor)
    elif record["successor_id"]:
        lab.notes.append("successor %s could not be read; parts unknown" % record["successor_id"])
    if lab.key_wrong or lab.two_keys:
        lab.group = "key_problem"
    elif "stem" in lab.changed_parts:
        lab.group = "stem_changed"
    elif {"options", "key"} & set(lab.changed_parts):
        lab.group = "options_changed"
    elif lab.changed_parts == ["rationale"]:
        lab.group = "rationale_only"
    elif record["state"] == 2 and not record["successor_id"]:
        lab.group = "removed"
    elif record["state"] in (2, 3):
        lab.group = "replaced_unchanged"
    return lab


def is_control(record: dict) -> bool:
    """Active, never revised, and not itself the successor of a changed question."""
    return record["state"] == 1 and not record["has_revision"] and not record["is_successor"]


def sample(labels: list[PilotLabel], per_group: int, seed: int, groups: tuple[str, ...] = GROUPS,
           controls: int | None = None) -> list[PilotLabel]:
    """`per_group` labels from each group (all when fewer), chosen with `seed` so a sample can be repeated.
    The other groups are drawn first, in the order given; then `controls` controls (default `per_group`),
    matched to the creation years of what was drawn (see the module docstring)."""
    rng = random.Random(seed)
    chosen = []
    for group in (g for g in groups if g != "control"):
        members = sorted((x for x in labels if x.group == group), key=lambda x: x.item_id)
        chosen += rng.sample(members, min(per_group, len(members)))
    if "control" in groups:
        pool = sorted((x for x in labels if x.group == "control"), key=lambda x: x.item_id)
        chosen += year_matched(pool, [x.created_year for x in chosen], per_group if controls is None else controls, rng)
    return chosen


def year_matched(pool: list[PilotLabel], years: list[int | None], n: int, rng: random.Random) -> list[PilotLabel]:
    """`n` controls whose creation years follow `years` (largest remainder); a year with too few
    controls is made up from the nearest years. With no years to match, a plain random draw."""
    known = [y for y in years if y is not None]
    if not known:
        return rng.sample(pool, min(n, len(pool)))
    counts: dict[int, int] = {}
    for y in known:
        counts[y] = counts.get(y, 0) + 1
    share = {y: n * c / len(known) for y, c in counts.items()}
    want = {y: int(s) for y, s in share.items()}
    for y in sorted(share, key=lambda y: (-(share[y] - want[y]), -y))[:n - sum(want.values())]:
        want[y] += 1
    by_year: dict[int | None, list[PilotLabel]] = {}
    for x in pool:
        by_year.setdefault(x.created_year, []).append(x)
    chosen, short = [], 0
    for y in sorted(want):
        members = by_year.get(y, [])
        take = min(want[y], len(members))
        picked = rng.sample(members, take)
        chosen += picked
        short += want[y] - take
        by_year[y] = [x for x in members if x not in picked]
    for y in sorted((y for y in by_year if y is not None),
                    key=lambda y: (min(abs(y - k) for k in want), -y)):
        if short <= 0:
            break
        picked = rng.sample(by_year[y], min(short, len(by_year[y])))
        chosen += picked
        short -= len(picked)
    return chosen


def _failed_steps(review: ItemReview) -> int:
    n = sum(1 for j in review.judgements if j.outcome == "failed")
    n += sum(1 for j in review.judgements if j.web_check and j.web_check.outcome == "failed")
    n += sum(1 for r in review.reviewer_reports if r.outcome == "failed")
    n += sum(1 for c in review.case_checks if c.outcome != "ok")
    n += sum(1 for a in review.blind_answers if a.outcome != "ok")
    return n + (0 if review.claim_set.status == "ok" else 1)


def score_item(review: ItemReview, lab: PilotLabel) -> PilotItemScore:
    """Minor concerns (harm_concerns.is_minor, worked out again so older stored reviews score the same
    way) are counted apart and left out of the rates."""
    minor = [c for c in review.harm_concerns if harm_concerns.is_minor(c)]
    concerns = [c for c in review.harm_concerns if not harm_concerns.is_minor(c)]
    parts = sorted({_PART_OF[c.part] for c in concerns if c.part in _PART_OF})
    types = sorted({c.concern_type for c in concerns})
    return PilotItemScore(
        item_id=review.item_id, group=lab.group, route=review.route, risk=review.risk, concerns=len(concerns),
        minor_concerns=len(minor), concern_parts=parts, concern_types=types,
        flagged_changed_part=(bool(set(parts) & set(lab.changed_parts)) if lab.changed_parts else None),
        key_flagged=bool({"possible_wrong_key", "another_answer_defensible"} & set(types)),
        serious=review.route == "urgent_physician" or any((c.severity or 0) >= 3 for c in concerns),
        failed_steps=_failed_steps(review))


def score(reviews: list[ItemReview], labels: list[PilotLabel], seed: int,
          skipped: list[tuple[str, str]] | None = None) -> PilotReport:
    by_id = {x.item_id: x for x in labels}
    items = [score_item(r, by_id[r.item_id]) for r in reviews if r.item_id in by_id]
    groups = []
    for group in GROUPS:
        mine = [s for s in items if s.group == group]
        if not mine:
            continue
        changed = [s for s in mine if s.flagged_changed_part is not None]
        routes: dict[str, int] = {}
        for s in mine:
            routes[s.route] = routes.get(s.route, 0) + 1
        groups.append(PilotGroupScore(
            group=group, n=len(mine), any_concern=_rate(mine, lambda s: s.concerns > 0),
            flagged_changed_part=_rate(changed, lambda s: s.flagged_changed_part) if changed else None,
            key_flagged=_rate(mine, lambda s: s.key_flagged), serious=_rate(mine, lambda s: s.serious),
            routes=routes))
    notes = ["A changed part was edited, not necessarily harmful; compare every rate with the control group.",
             "Labels come from the item bank by code (successor diff, RevisionReason); no model labelled anything."]
    return PilotReport(seed=seed, groups=groups, items=items, skipped=list(skipped or []), notes=notes)


def _rate(items: list, test) -> float:
    return round(sum(1 for s in items if test(s)) / len(items), 3) if items else 0.0
