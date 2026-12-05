"""Turns a reviewer's raw output into a trusted record. Code only.

The proxy model may not enforce the JSON schema, so everything the schema promises is checked
again here. Anything wrong is kept visible rather than repaired silently:
  - a blind answer that is not one of the item's options makes the pass "failed";
  - a rating for a claim the reviewer was not given is dropped and listed as a problem;
  - a claim rated twice keeps its worst severity (when unsure, the more cautious reading);
  - a judged claim the reviewer did not rate is listed in `unrated_claim_ids`, which keeps that
    claim away from the lowest-touch route;
  - a harm-if-chosen rating for an option that is not a distractor is dropped and listed; a
    distractor rated twice keeps the worst; one not rated is listed in `unrated_distractors`.
"""

from pydantic import ValidationError

from schemas.claim_schema import Claim
from schemas.item_schema import Item
from schemas.reviewer_schema import (BlindAnswer, BlindAnswerOutput, ClaimRating, DistractorHarm, HarmReviewOutput,
                                     Omission, ReviewerReport)
from services import rubric_service


def build_blind_answer(item: Item, reviewer: str, raw, model: str = "") -> BlindAnswer:
    try:
        out = BlindAnswerOutput.model_validate(raw)
    except ValidationError as exc:
        return BlindAnswer(reviewer=reviewer, model=model, outcome="failed",
                           problems=["blind answer has a bad shape: %s" % exc.errors()[0]["msg"]])
    if out.answer not in item.options:
        return BlindAnswer(reviewer=reviewer, model=model, outcome="failed",
                           problems=["blind answer %r is not an option" % out.answer])
    problems = ["also_defensible %r is not an option; ignored" % o for o in out.also_defensible
                if o not in item.options]
    defensible = sorted({o for o in out.also_defensible if o in item.options and o != out.answer})
    return BlindAnswer(reviewer=reviewer, model=model, outcome="ok", answer=out.answer, also_defensible=defensible,
                       confidence=out.confidence, explanation=out.explanation, problems=problems)


def build_reviewer_report(claims: list[Claim], reviewer: str, raw, model: str = "",
                          prompt_sha256: str = "", distractors: list[str] | None = None) -> ReviewerReport:
    """`distractors`: the item's wrong options; each needs a harm-if-chosen rating (None: not checked)."""
    base = dict(reviewer=reviewer, model=model, prompt_sha256=prompt_sha256)
    try:
        out = HarmReviewOutput.model_validate(raw)
    except ValidationError as exc:
        return ReviewerReport(outcome="failed", unrated_claim_ids=[c.id for c in claims],
                              problems=["review has a bad shape: %s" % exc.errors()[0]["msg"]], **base)
    known = {c.id for c in claims}
    types = set(rubric_service.load_rubric()["problem_types"]) | {"none"}
    problems, ratings = [], {}
    for r in out.ratings:
        if r.claim_id not in known:
            problems.append("rating for unknown claim %s dropped" % r.claim_id)
            continue
        if r.problem_type not in types:
            problems.append("%s: unknown problem type %r" % (r.claim_id, r.problem_type))
        current = ratings.get(r.claim_id)
        if current is None or r.severity > current.severity:
            ratings[r.claim_id] = ClaimRating(**r.model_dump())
    unrated = [c.id for c in claims if c.id not in ratings]
    if unrated:
        problems.append("did not rate %s" % ", ".join(unrated))
    omissions = [Omission(reviewer=reviewer, **o.model_dump()) for o in out.omissions]
    harm = {}
    for d in out.distractor_harm:
        if distractors is not None and d.option not in distractors:
            problems.append("harm rating for %s dropped: not a distractor" % d.option)
            continue
        if d.option not in harm or d.severity > harm[d.option].severity:  # rated twice: keep the worst
            harm[d.option] = DistractorHarm(**d.model_dump())
    unrated_options = [o for o in distractors or [] if o not in harm]
    if unrated_options:
        problems.append("did not rate harm if chosen for %s" % ", ".join(unrated_options))
    return ReviewerReport(outcome="ok", ratings=list(ratings.values()), omissions=omissions,
                          unrated_claim_ids=unrated, distractor_harm=list(harm.values()),
                          unrated_distractors=unrated_options, problems=problems, **base)
