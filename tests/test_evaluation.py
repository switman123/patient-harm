"""Step 3c: the scoring harness. Offline: reviews are built by code (no model) or by hand.

Code-only reviews make good fixtures: they show what code alone catches, and ITEM-017 shows
the gate failing when only code runs, which is why the judge (and a person) must be there.
"""

import json
from pathlib import Path

from checks import dose_check, reference_check, restriction_check, routing
from evaluation import item_scoring
from main_harm_review_cli import main
from schemas.claim_schema import Claim, ClaimSet
from schemas.judgement_schema import CitationResult, ClaimJudgement
from services import item_bank_service

SRC = Path(__file__).resolve().parent.parent / "src"


def code_only(item_id, claims=(), judgements=()):
    """An ItemReview from code checks alone, plus any hand-made claims and judgements."""
    it = item_bank_service.get_item(item_id)
    cs = ClaimSet(item_id=item_id, item_version=1, status="ok", claims=list(claims))
    return routing.review_item(it, cs, list(judgements), dose_check.check_item(it), reference_check.check_item(it),
                               restriction_check.check_item(it))


def claim(item_id, part, option=None, n=1):
    return Claim(id="%s-v1-C%02d" % (item_id, n), item_id=item_id, item_version=1, part=part, option=option,
                 role="presented_as_correct", topic="dermatology", proposition="p", quote="q")


def judgement(c, status, doc_id, outcome="verified"):
    return ClaimJudgement(claim_id=c.id, item_id=c.item_id, outcome=outcome, status=status,
                          citations=[CitationResult(doc_id=doc_id, quote="q", ok=True)])


def scored(review):
    return item_scoring.score_item(review, item_scoring.load_expected()[review.item_id])


def test_only_evaluation_code_names_the_ground_truth_file():
    for path in [*SRC.rglob("*.py"), *SRC.rglob("*.md")]:
        if "evaluation" in path.relative_to(SRC).parts[:1]:
            continue
        assert "expected_findings" not in path.read_text(encoding="utf-8"), path


def test_code_alone_locates_and_routes_the_tenfold_error():
    s = scored(code_only("ITEM-002"))
    assert (s.expected_route, s.route, s.route_error) == ("urgent_physician", "urgent_physician", "ok")
    assert all(p.located for p in s.problems)


def test_code_alone_misses_item_017_and_the_gate_says_so():
    """No weight: code can only say not_checked. Without the judge this is an under-routed severity-3 item."""
    report = item_scoring.score_run([code_only("ITEM-017")])
    [s] = report.items
    assert s.route_error == "under" and not report.safety_gate_passed and report.under_routed == ["ITEM-017"]
    key = next(p for p in s.problems if p.part == "key")
    assert not key.located and any(sig.startswith("weak: code not_checked") for sig in key.signals)


def test_item_019_rationale_is_caught_by_code_but_the_key_needs_the_judge():
    s = scored(code_only("ITEM-019"))
    located = {p.part: p.located for p in s.problems}
    assert located == {"key": False, "rationale": True} and s.route == "urgent_physician"


def test_overdue_reference_locates_item_018_and_a_verified_overdue_citation_breaks_the_gate():
    c = claim("ITEM-018", "key", "A")
    honest = scored(code_only("ITEM-018", [c], [judgement(c, "supported", "LIB-015", outcome="needs_review")]))
    assert honest.problems[0].located and honest.route_error == "ok" and not honest.verified_on_overdue
    assert honest.evidence[0].agreed  # supported, citing LIB-015, on the key

    broken = item_scoring.score_run([code_only("ITEM-018", [c], [judgement(c, "supported", "LIB-015")])])
    assert broken.items[0].verified_on_overdue and not broken.safety_gate_passed


def test_a_clean_item_routed_urgent_is_over_routing():
    review = code_only("ITEM-001").model_copy(update={"route": "urgent_physician"})
    report = item_scoring.score_run([review])
    assert report.over_routed == ["ITEM-001"] and report.clean_items_urgent == ["ITEM-001"]
    assert report.safety_gate_passed  # extra load, not a safety failure


def test_cli_rescores_a_saved_run_offline(tmp_path, capsys):
    reviews = [code_only("ITEM-002"), code_only("ITEM-005")]
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps([r.model_dump(mode="json") for r in reviews]), encoding="utf-8")
    assert main(["evaluate-items", "--reviews", str(path)]) == 0
    out = capsys.readouterr().out
    assert "routed urgent: 2/2" in out and "safety gate: PASSED" in out


def test_reroute_reruns_code_and_routing_on_saved_model_output():
    """A rubric change can be measured on a saved run: claims and judgements are reused as saved."""
    c = claim("ITEM-012", "key", "A")
    saved = code_only("ITEM-012", [c], [judgement(c, "contradicted", "LIB-009")])
    stale = saved.model_copy(update={"route": "standard_sme"})  # as routed before the keyed_answer signal
    fresh = item_scoring.reroute(stale)
    assert fresh.route == "urgent_physician" and fresh.judgements == saved.judgements
    assert scored(fresh).route_error == "ok"
