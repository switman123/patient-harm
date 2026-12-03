"""Step 0 checks: the synthetic data and rubric are internally consistent."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def test_items_are_well_formed():
    items = load("data/synthetic/items.json")
    docs = {d["id"] for d in load("data/synthetic/library.json")["documents"]}
    assert len({i["id"] for i in items}) == len(items)
    for item in items:
        assert item["key"] in item["options"]
        assert set(item["references"]) <= docs


def test_ground_truth_and_comments_point_at_real_items():
    ids = {i["id"] for i in load("data/synthetic/items.json")}
    rubric = load("config/rubric.json")
    expected = load("data/synthetic/expected_findings.json")["items"]
    assert {e["item_id"] for e in expected} == ids
    for entry in expected:
        for p in entry["problems"]:
            assert p["type"] in rubric["problem_types"]
            assert p["part"] in rubric["claim_parts"]
            assert str(p["severity"]) in rubric["severity"]
    assert {c["item_id"] for c in load("data/synthetic/comments.json")} <= ids
