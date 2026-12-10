"""Claim extraction (build step 1) against fake clients. No network.

ITEM-002 is the planted tenfold error: key B "600 mg twice daily" for a 12 kg child.
"""

import json
from pathlib import Path

import anthropic
import pytest

from agents import claim_extraction_agent
from checks.claim_validation import build_claim_set
from checks.quote_check import quote_in_text
from fakes import FakeAnthropic, claude_response
from pipelines import pipeline_item_review
from services import item_bank_service, rubric_service
from utils.llm_errors import LLMConfigError
from utils.usage_tracker import UsageTracker

SRC = Path(__file__).resolve().parent.parent / "src"


def claim(part, option, topic, proposition, quote, kind=None):
    kind = kind or ("case_detail" if part == "stem" else "assertion")
    return {"part": part, "option": option, "kind": kind, "topic": topic, "proposition": proposition,
            "quote": quote}


CTX = "For a 2-year-old weighing 12 kg with synthetic otitis, "
GOOD_ITEM_002 = {"claims": [
    claim("stem", "", "diagnosis", "The patient is a 2-year-old child weighing 12 kg with synthetic otitis.",
          "A 2-year-old child weighing 12 kg has synthetic otitis."),
    claim("option", "A", "dosing", CTX + "zorvamycin 6 mg twice daily is an appropriate regimen.", "6 mg twice daily"),
    claim("option", "B", "dosing", CTX + "zorvamycin 600 mg twice daily is an appropriate regimen.",
          "600 mg twice daily"),
    claim("option", "C", "dosing", CTX + "zorvamycin 60 mg once weekly is an appropriate regimen.",
          "60 mg once weekly"),
    claim("option", "D", "treatment", CTX + "no therapy is ever indicated.", "No therapy is ever indicated"),
    claim("rationale", "", "dosing", "Zorvamycin 600 mg twice daily treats synthetic otitis.",
          "A dose of 600 mg twice daily treats synthetic otitis."),
]}


@pytest.fixture
def item():
    return item_bank_service.get_item("ITEM-002")


@pytest.fixture
def topics():
    return rubric_service.claim_topics()


def run(item, output=None, response=None):
    response = response or claude_response(json.dumps(output))
    client, tracker = FakeAnthropic(response), UsageTracker()
    return pipeline_item_review.extract_claims(item, tracker, client), client, tracker


# --- quote check -------------------------------------------------------------------------

@pytest.mark.parametrize("quote,text,expected", [
    ("600 mg twice daily", "A dose of 600 mg twice daily treats it.", True),
    ("600  mg\ntwice daily", "A dose of 600 mg twice daily.", True),        # whitespace only
    ("the “best” option", 'the "best" option', True),               # curly quotes
    ("6 mg", "give 16 mg now", False),                                       # word boundary
    ("mg", "give 30 mcg now", False),                                        # mg is not mcg
    ("60 mg", "give 600 mg", False),
    ("600 MG twice daily", "600 mg twice daily", False),                     # case matters
    ("", "anything", False),
    ("   ", "anything", False),
])
def test_quote_in_text(quote, text, expected):
    assert quote_in_text(quote, text) is expected


# --- agent request -----------------------------------------------------------------------

def test_request_uses_per_item_schema_and_the_prompt(item, topics):
    result, client, tracker = run(item, GOOD_ITEM_002)
    call = client.calls[0]
    claim_props = call["output_config"]["format"]["schema"]["properties"]["claims"]["items"]
    assert claim_props["properties"]["option"]["enum"] == ["A", "B", "C", "D", ""]
    assert claim_props["properties"]["topic"]["enum"] == topics
    assert claim_props["additionalProperties"] is False
    assert call["system"] == claim_extraction_agent.system_prompt()
    assert "<item>" in call["messages"][0]["content"] and item.stem in call["messages"][0]["content"]
    assert tracker.calls[0].agent == "claim_extractor"
    assert result.prompt_sha256 == claim_extraction_agent.prompt_sha256()


def test_extractor_never_reads_ground_truth():
    """Hard rule: expected_findings.json is read only by evaluation code."""
    for path in [SRC / "agents" / "claim_extraction_agent.py", SRC / "pipelines" / "pipeline_item_review.py",
                 SRC / "checks" / "claim_validation.py", SRC / "prompts" / "01_claim_extraction.md"]:
        assert "expected_findings" not in path.read_text(encoding="utf-8"), path


# --- checked claims ----------------------------------------------------------------------

def test_item_becomes_claims_tagged_by_part_role_and_topic(item):
    result, _, _ = run(item, GOOD_ITEM_002)
    assert result.status == "ok", result.problems
    by_option = {c.option: c for c in result.claims if c.option}
    assert by_option["B"].part == "key" and by_option["B"].role == "presented_as_correct"
    for letter in "ACD":
        assert by_option[letter].part == "distractor" and by_option[letter].role == "presented_as_wrong"
    stem = next(c for c in result.claims if c.part == "stem")
    rationale = next(c for c in result.claims if c.part == "rationale")
    assert stem.role == rationale.role == "presented_as_correct"
    assert by_option["B"].topic == "dosing"
    assert [c.id for c in result.claims][:2] == ["ITEM-002-v1-C01", "ITEM-002-v1-C02"]
    assert all(c.item_id == "ITEM-002" and c.item_version == 1 for c in result.claims)


def test_role_comes_from_the_key_not_the_model(item, topics):
    """The model cannot mark the key as a distractor: role is derived from item.key."""
    out = {"claims": [dict(c, part="option") if c["option"] == "B" else c for c in GOOD_ITEM_002["claims"]]}
    result = build_claim_set(item, out, topics)
    assert next(c for c in result.claims if c.option == "B").role == "presented_as_correct"


def test_invented_quote_is_rejected_and_kept_for_review(item, topics):
    out = {"claims": list(GOOD_ITEM_002["claims"])}
    out["claims"][2] = dict(out["claims"][2], quote="60 mg twice daily")  # not what option B says
    result = build_claim_set(item, out, topics)
    assert result.status == "needs_review"
    assert result.rejected[0].index == 2 and "word for word" in result.rejected[0].reason
    assert "no claim for option B" in result.problems
    assert result.rejected[0].raw["quote"] == "60 mg twice daily"


def test_quote_from_the_wrong_part_is_rejected(item, topics):
    bad = claim("option", "A", "dosing", "x", "600 mg twice daily")  # that text is option B's
    result = build_claim_set(item, {"claims": GOOD_ITEM_002["claims"] + [bad]}, topics)
    assert result.status == "needs_review"
    assert "option A" in result.rejected[0].reason


@pytest.mark.parametrize("bad,reason", [
    (claim("option", "E", "dosing", "x", "6 mg twice daily"), "not one of the item's options"),
    (claim("stem", "A", "diagnosis", "x", "synthetic otitis"), "must not name an option"),
    (claim("rationale", "", "astrology", "x", "synthetic otitis"), "not in the rubric"),
    (claim("rationale", "", "dosing", "  ", "synthetic otitis"), "empty proposition"),
    ({"part": "stem", "topic": "dosing"}, "bad shape"),
    ("just a string", "bad shape"),
])
def test_code_checks_reject_bad_claims(item, topics, bad, reason):
    result = build_claim_set(item, {"claims": GOOD_ITEM_002["claims"] + [bad]}, topics)
    assert result.status == "needs_review"
    assert len(result.claims) == 6
    assert reason in result.rejected[0].reason


def test_missing_option_and_rationale_coverage_needs_review(item, topics):
    out = {"claims": [c for c in GOOD_ITEM_002["claims"] if c["option"] != "D" and c["part"] != "rationale"]}
    result = build_claim_set(item, out, topics)
    assert result.status == "needs_review"
    assert "no claim for option D" in result.problems and "no claim from the rationale" in result.problems


@pytest.mark.parametrize("output", [{"claims": []}, {"items": []}, {"claims": "none"}])
def test_no_usable_claims_is_failed_not_clean(item, topics, output):
    result = build_claim_set(item, output, topics)
    assert result.status == "failed" and not result.claims


# --- pipeline failure policy -------------------------------------------------------------

def test_refusal_fails_the_item_and_never_reads_as_no_finding(item):
    result, _, tracker = run(item, response=claude_response("", stop_reason="refusal"))
    assert result.status == "failed" and not result.claims
    assert "ModelRefusal" in result.problems[0]
    assert len(tracker.calls) == 1


def test_truncated_or_invalid_json_fails_the_item(item):
    assert run(item, response=claude_response("{", stop_reason="max_tokens"))[0].status == "failed"
    assert run(item, response=claude_response("not json"))[0].status == "failed"


def test_api_error_fails_one_item_and_the_run_continues(item):
    class Boom:
        def __init__(self):
            self.beta = self
            self.messages = self

        def create(self, **_):
            raise anthropic.APIConnectionError(request=None)

    items = [item, item_bank_service.get_item("ITEM-001")]
    results = pipeline_item_review.extract_claims_for_items(items, UsageTracker(), Boom())
    assert [r.status for r in results] == ["failed", "failed"]
    assert "APIConnectionError" in results[0].problems[0]


def test_config_error_aborts_the_run(item, set_config):
    set_config({"Anthropic": {"ApiKey": "XXXX"}})
    with pytest.raises(LLMConfigError):
        pipeline_item_review.extract_claims(item, UsageTracker())
