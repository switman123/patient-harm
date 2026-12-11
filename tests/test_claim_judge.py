"""Evidence library tools, MCP transport, tool loop and citation checks (build step 2). No network.

The synthetic library: LIB-001 zorvamycin 10 mg/kg/day (active), LIB-003 quillon fever 7 days
(retired, superseded by LIB-004 5 days), LIB-007 and LIB-008 disagree on the varrow vaccine.
"""

import asyncio
import json
from pathlib import Path

import pytest

from agents import claim_judge_agent
from checks.citation_check import build_judgement
from fakes import FakeAnthropic, claude_response, claude_tool_use
from mcp_servers import library_server
from pipelines import pipeline_item_review
from schemas.claim_schema import Claim
from services import library_service
from tools import library_tools
from tools.library_tools import ToolSession
from utils import llm_clients
from utils.llm_errors import LLMConfigError, ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

SRC = Path(__file__).resolve().parent.parent / "src"
LIB001_DOSE = "Zorvamycin for synthetic otitis is dosed at 10 mg/kg/day divided twice daily."


def make_claim(n=1, proposition="Zorvamycin 600 mg twice daily treats synthetic otitis in a 12 kg child."):
    return Claim(id="ITEM-002-v1-C%02d" % n, item_id="ITEM-002", item_version=1, part="key", option="B",
                 role="presented_as_correct", topic="dosing", proposition=proposition, quote="600 mg twice daily")


def answer(status, *citations, explanation="because"):
    return {"status": status, "citations": [{"doc_id": d, "quote": q} for d, q in citations],
            "explanation": explanation}


SEARCH = ("tu_1", "search_library", {"query": "zorvamycin otitis dose", "drug": "zorvamycin",
                                     "include_retired": False})


# --- library service and tools -----------------------------------------------------------

def test_search_excludes_retired_unless_asked():
    assert "LIB-003" not in [d.id for d in library_service.search("quillon fever therapy days")]
    with_retired = [d.id for d in library_service.search("quillon fever therapy days", include_retired=True)]
    assert {"LIB-003", "LIB-004"} <= set(with_retired)


def test_search_ranks_the_named_drug_first_and_returns_nothing_for_no_match():
    assert library_service.search("dose twice daily", drug="zorvamycin")[0].id == "LIB-001"
    assert library_service.search("xylophone quartz") == []


def test_tools_return_documents_without_dose_rules_and_structured_errors():
    hit = library_tools.search_library("zorvamycin", "zorvamycin", False)
    doc = hit["results"][0]
    assert doc["doc_id"] == "LIB-001" and doc["status"] == "active" and "dose_rules" not in doc
    assert hit["library_version"] == library_service.library_version()
    missing = library_tools.get_document("LIB-999")
    assert missing == {"isError": True, "isRetryable": False, "errorCategory": "not_found",
                       "message": "no library document with id 'LIB-999'"}
    assert library_tools.search_library("  ")["errorCategory"] == "validation"


def test_session_scopes_tools_and_records_what_the_model_saw():
    session = ToolSession("claim_judge")
    assert [t["name"] for t in session.definitions()] == ["search_library", "get_document"]
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in session.definitions())
    session.execute("search_library", {"query": "zorvamycin", "drug": "", "include_retired": False})
    session.execute("get_document", {"doc_id": "LIB-013"})
    assert {"LIB-001", "LIB-013"} <= session.seen_doc_ids
    assert session.execute("delete_document", {"doc_id": "LIB-001"})["errorCategory"] == "permission"
    assert session.execute("get_document", {"id": "LIB-001"})["errorCategory"] == "validation"
    assert [t["isError"] for t in session.trace] == [False, False, True, True]
    assert ToolSession("claim_extractor").definitions() == []  # unlisted agents get no tools


def test_mcp_server_serves_the_same_tools():
    server = library_server.build_server()

    async def run():
        tools = await server.list_tools()
        result = await server.call_tool("get_document", {"doc_id": "LIB-001"})
        return tools, result

    tools, result = asyncio.run(run())
    assert sorted(t.name for t in tools) == ["get_document", "search_library"]
    assert json.loads(result.content[0].text) == library_tools.get_document("LIB-001")


# --- tool loop in llm_clients -------------------------------------------------------------

def test_tool_loop_runs_tools_and_returns_the_final_structured_answer():
    final = answer("contradicted", ("LIB-001", LIB001_DOSE))
    client, tracker = FakeAnthropic(claude_tool_use(SEARCH), claude_response(json.dumps(final))), UsageTracker()
    session = ToolSession("claim_judge")
    raw = claim_judge_agent.judge(make_claim(), client, tracker, session)
    assert raw == final
    first, second = client.calls
    assert first["tools"] == session.definitions() and "tool_choice" not in first
    point = first["output_config"]["format"]["schema"]["properties"]["points"]["items"]
    assert point["properties"]["status"]["enum"][0] == "supported" and "partly_supported" not in point["properties"]["status"]["enum"]
    result_block = second["messages"][2]["content"][0]
    assert result_block["tool_use_id"] == "tu_1" and result_block["is_error"] is False
    assert "LIB-001" in result_block["content"]
    assert [r.agent for r in tracker.calls] == ["claim_judge", "claim_judge"]


def test_tool_error_is_sent_back_flagged():
    bad = ("tu_9", "get_document", {"doc_id": "LIB-999"})
    client = FakeAnthropic(claude_tool_use(bad), claude_response(json.dumps(answer("not_found"))))
    claim_judge_agent.judge(make_claim(), client, UsageTracker(), ToolSession("claim_judge"))
    block = client.calls[1]["messages"][2]["content"][0]
    assert block["is_error"] is True and json.loads(block["content"])["errorCategory"] == "not_found"


def test_tool_loop_fails_when_turns_run_out(set_config):
    set_config({"AgentMaxTurns": {"claim_judge": 2}})
    client = FakeAnthropic(claude_tool_use(SEARCH), claude_tool_use(SEARCH))
    with pytest.raises(ModelOutputError, match="within 2 turns"):
        claim_judge_agent.judge(make_claim(), client, UsageTracker(), ToolSession("claim_judge"))


def test_refusal_mid_loop_raises():
    client = FakeAnthropic(claude_tool_use(SEARCH), claude_response("", stop_reason="refusal"))
    with pytest.raises(ModelRefusal):
        claim_judge_agent.judge(make_claim(), client, UsageTracker(), ToolSession("claim_judge"))


def test_tool_loop_refuses_a_litellm_agent(set_config):
    set_config({"AgentProviders": {"claim_judge": "LiteLLM"}})
    with pytest.raises(LLMConfigError, match="Claude provider"):
        llm_clients.run_tool_loop(None, UsageTracker(), agent="claim_judge", system="s", user="u",
                                  tools=[], execute=None)


def test_judge_sees_the_claim_but_never_ground_truth_or_the_key():
    message = claim_judge_agent.user_message(make_claim())
    assert "600 mg twice daily" in message and "presented_as_correct" not in message
    for path in [SRC / "agents" / "claim_judge_agent.py", SRC / "checks" / "citation_check.py",
                 SRC / "tools" / "library_tools.py", SRC / "prompts" / "02_claim_judge.md"]:
        assert "expected_findings" not in path.read_text(encoding="utf-8"), path


# --- citation checks -----------------------------------------------------------------------

SEEN = {"LIB-001", "LIB-003", "LIB-004", "LIB-007", "LIB-008"}


def test_exact_citation_from_a_seen_document_is_verified():
    j = build_judgement(make_claim(), answer("contradicted", ("LIB-001", LIB001_DOSE)), SEEN)
    assert j.outcome == "verified" and j.status == "contradicted" and not j.problems
    assert j.citations[0].ok and j.citations[0].doc_status == "active"
    assert j.library_version == library_service.library_version()


def test_whitespace_differences_still_pass():
    j = build_judgement(make_claim(), answer("contradicted", ("LIB-001", "dosed at  10 mg/kg/day\ndivided")), SEEN)
    assert j.outcome == "verified"


@pytest.mark.parametrize("raw,problem", [
    (answer("contradicted", ("LIB-001", "dosed at 10 mg/kg per day")), "not in LIB-001 word for word"),
    (answer("contradicted", ("LIB-001", "dosed at 10 mg/kg/day ... twice daily")), "word for word"),
    (answer("supported", ("LIB-013", "Infants should be placed to sleep on their backs")), "never returned"),
    (answer("supported", ("LIB-404", "anything")), "no library document"),
    (answer("not_found", ("LIB-001", LIB001_DOSE)), "not_found must cite nothing"),
    (answer("supported"), "needs at least one verified citation"),
    (answer("supported", ("LIB-003", "Children with quillon fever should receive 7 days of therapy.")),
     "cites retired LIB-003"),
    (answer("expired", ("LIB-004", "should receive 5 days of therapy")), "retired document"),
    (answer("conflicting", ("LIB-007", "The varrow vaccine is recommended")), "two or more current"),
])
def test_bad_citations_need_review_and_keep_the_judges_answer(raw, problem):
    j = build_judgement(make_claim(), raw, SEEN)
    assert j.outcome == "needs_review" and j.status == raw["status"]
    assert any(problem in p for p in j.problems), j.problems


def test_expired_and_conflicting_pass_when_cited_properly():
    expired = answer("expired", ("LIB-003", "Children with quillon fever should receive 7 days of therapy."))
    conflicting = answer("conflicting", ("LIB-007", "The varrow vaccine is recommended for all children"),
                         ("LIB-008", "no longer recommended as a routine childhood vaccine"))
    assert build_judgement(make_claim(), expired, SEEN).outcome == "verified"
    assert build_judgement(make_claim(), conflicting, SEEN).outcome == "verified"


def test_bad_shape_or_unknown_status_fails():
    assert build_judgement(make_claim(), {"status": "safe", "citations": [], "explanation": ""}, SEEN).outcome == "failed"
    assert build_judgement(make_claim(), "nope", SEEN).outcome == "failed"


# --- pipeline -------------------------------------------------------------------------------

def test_pipeline_judges_claims_in_order_and_a_failure_is_never_not_found(set_config):
    set_config({"Pipeline": {"MaxWorkers": 1}})  # deterministic order of fake responses
    good = answer("contradicted", ("LIB-001", LIB001_DOSE))
    client = FakeAnthropic(claude_tool_use(SEARCH), claude_response(json.dumps(good)),
                           claude_response("", stop_reason="refusal"))
    tracker = UsageTracker()
    first, second = pipeline_item_review.judge_claims([make_claim(1), make_claim(2)], tracker, client)
    assert (first.claim_id, first.outcome, first.status) == ("ITEM-002-v1-C01", "verified", "contradicted")
    assert first.tool_calls[0]["tool"] == "search_library"
    assert (second.outcome, second.status) == ("failed", None)
    assert "ModelRefusal" in second.problems[0]
    assert len(tracker.calls) == 3


def test_a_citation_from_an_unsearched_document_is_caught_end_to_end(set_config):
    set_config({"Pipeline": {"MaxWorkers": 1}})
    lazy = answer("supported", ("LIB-001", LIB001_DOSE))  # answers without calling any tool
    [j] = pipeline_item_review.judge_claims([make_claim()], UsageTracker(), FakeAnthropic(claude_response(json.dumps(lazy))))
    assert j.outcome == "needs_review" and "never returned" in j.problems[0]


def test_no_claims_means_no_calls():
    assert pipeline_item_review.judge_claims([], UsageTracker(), client=object()) == []
