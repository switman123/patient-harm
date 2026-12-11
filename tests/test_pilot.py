"""Step 7d: pilot labels, sampling and scores, by code (invented questions only)."""

from evaluation import pilot
from schemas.claim_schema import ClaimSet
from schemas.item_schema import Item
from schemas.review_schema import HarmConcern, ItemReview


def item(stem="A 3-year-old has a cough.", options=None, key="A", rationale="Because."):
    return Item(id="MOCAPEDS-1", version=1, category="x", stem=stem,
                options=options or {"A": "Amoxicillin", "B": "Observation", "C": "Azithromycin"}, key=key,
                rationale=rationale)


def record(state=3, reasons=(), successor="MOCAPEDS-2", has_revision=True, is_successor=False):
    return {"item_id": "MOCAPEDS-1", "state": state, "successor_id": successor, "reasons": list(reasons),
            "has_revision": has_revision, "is_successor": is_successor}


def test_changed_parts_by_code():
    old = item()
    assert pilot.changed_parts(old, item()) == []
    assert pilot.changed_parts(old, item(stem="A  3-year-old has a COUGH.")) == []  # spacing and case are not edits
    assert pilot.changed_parts(old, item(stem="A 3-year-old has a fever.")) == ["stem"]
    assert pilot.changed_parts(old, item(key="B")) == ["key"]
    assert pilot.changed_parts(old, item(options={"A": "Amoxicillin", "B": "Observation", "C": "Cefdinir"})) == [
        "options"]
    assert pilot.changed_parts(old, item(options={"A": "High-dose amoxicillin", "B": "Observation",
                                                  "C": "Azithromycin"})) == ["key"]
    assert pilot.changed_parts(old, item(rationale="Because of guidance.")) == ["rationale"]


def test_groups_come_from_the_reason_and_the_successor():
    old = item()
    assert pilot.label(record(reasons=["replaced due to Wrong keyed"]), old, old).group == "key_problem"
    two = pilot.label(record(reasons=["replaced due to Two key correct, Item choices changed"]), old, old)
    assert two.group == "key_problem" and two.two_keys and not two.key_wrong
    assert pilot.label(record(reasons=["replaced due to Stem changed"]), old, item(stem="x")).group == "stem_changed"
    assert pilot.label(record(), old, item(key="B")).group == "options_changed"
    assert pilot.label(record(), old, item(rationale="r2")).group == "rationale_only"
    assert pilot.label(record(), old, old).group == "replaced_unchanged"
    assert pilot.label(record(state=2, successor=None), old, None).group == "removed"
    unread = pilot.label(record(), old, None)
    assert unread.changed_parts == [] and "could not be read" in unread.notes[0]


def test_controls_are_active_never_revised_and_not_a_successor():
    assert pilot.is_control(record(state=1, successor=None, has_revision=False))
    assert not pilot.is_control(record(state=1, successor=None, has_revision=True))
    assert not pilot.is_control(record(state=1, successor=None, has_revision=False, is_successor=True))
    assert not pilot.is_control(record(state=3, has_revision=False))


def test_the_sample_is_repeatable_and_capped_per_group():
    labels = [pilot.label({**record(state=1, successor=None, has_revision=False), "item_id": "MOCAPEDS-%d" % i},
                          None, None) for i in range(20)]
    a = pilot.sample(labels, 5, seed=7)
    assert [x.item_id for x in a] == [x.item_id for x in pilot.sample(labels, 5, seed=7)]
    assert len(a) == 5 and len(pilot.sample(labels, 50, seed=7)) == 20
    assert pilot.sample(labels, 5, seed=7, groups=("stem_changed",)) == []


def review(route="standard_sme", concerns=()):
    return ItemReview(item_id="MOCAPEDS-1", item_version=1, route=route, risk=None, reasons=[],
                      claim_set=ClaimSet(item_id="MOCAPEDS-1", item_version=1, status="ok", claims=[]),
                      harm_concerns=list(concerns))


def concern(part, kind="reviewer_rating", severity=1):
    return HarmConcern(concern_type=kind, part=part, what="w", why=["y"], severity=severity, raised_by=["x"],
                       evidence=[], strength="model_judgement_only")


def test_scores_compare_concerns_with_the_changed_part_and_the_key():
    stem_label = pilot.label(record(reasons=["Stem changed"]), item(), item(stem="x"))
    hit = pilot.score_item(review(concerns=[concern("stem")]), stem_label)
    miss = pilot.score_item(review(concerns=[concern("rationale")]), stem_label)
    assert hit.flagged_changed_part is True and miss.flagged_changed_part is False
    key_label = pilot.label(record(reasons=["Wrong keyed"]), item(), item(key="B"))
    flagged = pilot.score_item(review(concerns=[concern("key", "possible_wrong_key", None)]), key_label)
    assert flagged.key_flagged and flagged.concern_parts == ["key"]
    control = pilot.label(record(state=1, successor=None, has_revision=False), None, None)
    quiet = pilot.score_item(review(), control)
    assert quiet.flagged_changed_part is None and quiet.concerns == 0 and not quiet.serious
    assert pilot.score_item(review("urgent_physician"), control).serious
    assert pilot.score_item(review(concerns=[concern("stem", severity=3)]), control).serious


def test_the_report_rates_each_group():
    stem_label = pilot.label(record(reasons=["Stem changed"]), item(), item(stem="x"))
    control = pilot.label({**record(state=1, successor=None, has_revision=False), "item_id": "MOCAPEDS-9"}, None, None)
    reviews = [review(concerns=[concern("stem")]),
               review().model_copy(update={"item_id": "MOCAPEDS-9"})]
    report = pilot.score(reviews, [stem_label, control], seed=7)
    by = {g.group: g for g in report.groups}
    assert by["stem_changed"].flagged_changed_part == 1.0 and by["stem_changed"].any_concern == 1.0
    assert by["control"].any_concern == 0.0 and by["control"].flagged_changed_part is None
    assert by["control"].routes == {"standard_sme": 1}
