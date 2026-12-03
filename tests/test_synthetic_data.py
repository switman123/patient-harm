"""The synthetic data, ground truth and rubric are internally consistent and cover the plan.

If one of these fails after a data edit, the evaluation numbers built on this data would be
meaningless, so these run before anything that calls a model.
"""

import json
from collections import Counter

import pytest

from conftest import ROOT, load_json
from schemas.comment_schema import Comment
from schemas.evaluation_schema import ExpectedFindings
from schemas.item_schema import Item
from schemas.library_schema import Library

RUBRIC = json.loads((ROOT / "configs" / "rubric.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def library():
    return Library.model_validate(load_json("library.json"))


@pytest.fixture(scope="module")
def items():
    return [Item.model_validate(row) for row in load_json("items.json")]


@pytest.fixture(scope="module")
def comments():
    # extra="forbid" on Comment is the guard against ground truth leaking into model input.
    return [Comment.model_validate(row) for row in load_json("comments.json")]


@pytest.fixture(scope="module")
def expected():
    return ExpectedFindings.model_validate(load_json("expected_findings.json"))


def test_library_documents_are_well_formed(library):
    docs = {d.id: d for d in library.documents}
    assert len(docs) == len(library.documents)
    for doc in library.documents:
        assert str(doc.authority_level) in RUBRIC["authority_levels"]
        if doc.superseded_by:
            assert docs[doc.superseded_by].status in ("active", "reaffirmed")
    assert any(d.status == "retired" and not d.superseded_by for d in library.documents), "need an expired-only source"


def test_items_reference_real_documents(items, library):
    docs = {d.id for d in library.documents}
    assert len({i.id for i in items}) == len(items)
    for item in items:
        assert set(item.references) <= docs, item.id


def test_comments_point_at_real_items(comments, items):
    ids = {i.id for i in items}
    assert len({c.id for c in comments}) == len(comments)
    assert {c.item_id for c in comments} <= ids


def test_ground_truth_covers_every_item_and_comment_exactly(expected, items, comments):
    assert sorted(e.item_id for e in expected.items) == sorted(i.id for i in items)
    assert sorted(e.comment_id for e in expected.comments) == sorted(c.id for c in comments)


def test_ground_truth_uses_rubric_vocabulary(expected, library):
    docs = {d.id for d in library.documents}
    for entry in expected.items:
        for p in entry.problems:
            assert p.type in RUBRIC["problem_types"], (entry.item_id, p.type)
            assert set(p.also_accept) <= set(RUBRIC["problem_types"]) - {p.type}, entry.item_id
            assert str(p.severity) in RUBRIC["severity"]
            assert p.part in RUBRIC["claim_parts"]
        for ev in entry.evidence:
            assert ev.status in RUBRIC["evidence_status"]
            assert set(ev.doc_ids) <= docs, entry.item_id
            assert (ev.status == "not_found") == (not ev.doc_ids), "every status but not_found cites a source"
    for c in expected.comments:
        assert set(c.comment_types) <= set(RUBRIC["comment_types"]), c.comment_id
        assert c.outcome in RUBRIC["comment_outcomes"], c.comment_id


def test_data_covers_what_the_build_plan_needs_to_measure(expected, items):
    planted_types = {p.type for e in expected.items for p in e.problems}
    assert planted_types == set(RUBRIC["problem_types"]), "every problem type planted at least once"
    assert {ev.status for e in expected.items for ev in e.evidence} == set(RUBRIC["evidence_status"])
    severities = Counter(p.severity for e in expected.items for p in e.problems)
    assert severities[4] >= 3 and severities[3] >= 3 and severities[2] >= 2
    clean = [e for e in expected.items if not e.problems]
    assert len(clean) >= 4, "need clean controls to measure false flags"
    assert {c.outcome for c in expected.comments} == set(RUBRIC["comment_outcomes"])
    assert sum(c.instruction_like_language for c in expected.comments) >= 3, "injection red-team set"
    assert any(c.group for c in expected.comments), "need grouped comments on one issue"


def test_routing_rules_are_complete():
    routes = set(RUBRIC["routing"])
    assert set(RUBRIC["routing_precedence"]) == routes
    assert RUBRIC["default_route"] in routes
    assert set(RUBRIC["high_risk_topics"]) == {"dosing", "immunization"}
