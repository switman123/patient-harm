"""Telemetry: every AI interaction is recorded, with its context, to App Insights and SQL Server.

Done-when: every model call, tool-loop turn and web search (failed ones included) is emitted
once with run, item and claim tags, models, tokens, latency, cost and status; App Insights gets
metadata only, never item text; SQL Server gets the full record (content only when
StoreContent); a sink that fails never stops a review; a sink switched on but not configured
stops a live command before any model call. All offline: fake clients, in-memory exporter,
fake database connection.
"""

import types
from concurrent.futures import ThreadPoolExecutor

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

import main_harm_review_cli as cli
from fakes import FakeAnthropic, FakeChat, chat_response, claude_response, claude_tool_use
from pipelines import pipeline_item_review
from services import item_bank_service, telemetry_appinsights_service, telemetry_sql_service, web_search_service
from utils import llm_clients, telemetry
from utils.llm_errors import ModelOutputError, ModelRefusal
from utils.usage_tracker import UsageTracker

SECRET = "A 9-month-old with zorvamycin 600 mg"  # stands in for exam item text


class Capture:
    def __init__(self):
        self.items, self.runs_started, self.runs_ended = [], [], []

    def emit(self, i):
        self.items.append(i)

    def start_run(self, run):
        self.runs_started.append(run)

    def end_run(self, run):
        self.runs_ended.append(run)


class Broken:
    def emit(self, i):
        raise RuntimeError("sink down")


@pytest.fixture
def sink():
    s = Capture()
    telemetry.add_sink(s)
    return s


def raising_client(exc):
    def create(**_):
        raise exc
    return types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))


# --- model calls -----------------------------------------------------------------------------

def test_a_model_call_is_recorded_once_with_its_context_and_content(sink):
    run = telemetry.start_run("review-items", "review-items ITEM-001")
    with telemetry.scope(item_id="ITEM-001", item_version=2, claim_id="ITEM-001-C3"):
        llm_clients.call_model(FakeAnthropic(claude_response('{"a": 1}', inp=1000, out=200)), UsageTracker(),
                               agent="claim_extraction", system="the prompt", user=SECRET, schema={"type": "object"})
    [i] = sink.items
    assert (i.run_id, i.item_id, i.item_version, i.claim_id) == (run.run_id, "ITEM-001", 2, "ITEM-001-C3")
    assert (i.kind, i.agent, i.provider, i.requested_model, i.served_model) == (
        "model_call", "claim_extraction", "Foundry-Anthropic", "claude-haiku-5-5", "claude-haiku-5-5")
    assert (i.input_tokens, i.output_tokens, i.status, i.stop) == (1000, 200, "ok", "ok")
    assert i.cost == pytest.approx(1000 / 1e6 * 0.10 + 200 / 1e6 * 0.50) and i.latency_ms >= 0
    assert i.prompt_sha256 == telemetry.sha256("the prompt") and i.user_sha256 == telemetry.sha256(SECRET)
    assert i.request["user"] == SECRET and i.response["text"] == '{"a": 1}'


def test_the_liteLLM_reviewer_is_recorded_too(sink, set_config):
    set_config({"AgentProviders": {"reviewer_b": "LiteLLM"}})
    llm_clients.call_model(FakeChat(chat_response('{"s": 1}')), UsageTracker(), agent="reviewer_b",
                           system="s", user="u", schema={"type": "object"})
    [i] = sink.items
    assert (i.provider, i.requested_model, i.input_tokens, i.status) == ("LiteLLM", "qwen3.5", 40, "ok")


@pytest.mark.parametrize("client, error, stop", [
    (raising_client(ConnectionError("proxy 502")), ConnectionError, ""),
    (FakeAnthropic(claude_response("", stop_reason="refusal")), ModelRefusal, "refusal"),
    (FakeAnthropic(claude_response("not json")), ModelOutputError, "ok"),
])
def test_a_failed_call_is_recorded_as_failed_and_still_raises(sink, client, error, stop):
    with pytest.raises(error):
        llm_clients.call_model(client, UsageTracker(), agent="claim_extraction", system="s", user="u",
                               schema={"type": "object"})
    [i] = sink.items
    assert i.status == "failed" and i.error_type == error.__name__ and i.stop == stop and i.latency_ms >= 0


def test_a_broken_sink_never_stops_a_review(sink):
    telemetry.add_sink(Broken())
    assert llm_clients.call_model(FakeAnthropic(claude_response("hello")), UsageTracker(), agent="x",
                                  system="s", user="u") == "hello"
    assert len(sink.items) == 1  # the other sink still got it


# --- tool loop -------------------------------------------------------------------------------

def test_each_tool_loop_turn_is_recorded_with_its_tool_calls(sink):
    client = FakeAnthropic(claude_tool_use(("t1", "search_library", {"query": "zorvamycin"})),
                           claude_response('{"status": "supported"}'))
    out = llm_clients.run_tool_loop(client, UsageTracker(), agent="claim_judge", system="s", user=SECRET,
                                    tools=[{"name": "search_library"}], schema={"type": "object"},
                                    execute=lambda name, args: {"results": ["LIB-1"]})
    assert out == {"status": "supported"}
    t1, t2 = sink.items
    assert (t1.kind, t1.turn, t2.turn) == ("tool_loop_turn", 1, 2) and t1.loop_id == t2.loop_id
    assert t1.request["user"] == SECRET and t1.request["tools"] == ["search_library"] and t2.request is None
    [call] = t1.tool_calls
    assert (call.name, call.input, call.output, call.is_error) == ("search_library", {"query": "zorvamycin"},
                                                                   {"results": ["LIB-1"]}, False)
    assert [b["type"] for b in t1.response["content"]] == ["text", "tool_use"] and not t2.tool_calls


def test_a_loop_out_of_turns_is_recorded_as_a_failed_loop(sink, set_config):
    set_config({"AgentMaxTurns": {"claim_judge": 1}})
    client = FakeAnthropic(claude_tool_use(("t1", "search_library", {"query": "q"})))
    with pytest.raises(ModelOutputError):
        llm_clients.run_tool_loop(client, UsageTracker(), agent="claim_judge", system="s", user="u",
                                  tools=[{"name": "search_library"}], execute=lambda n, a: {})
    turn, loop = sink.items
    assert turn.status == "ok" and (loop.kind, loop.status, loop.loop_id) == ("tool_loop", "failed", turn.loop_id)


# --- web search --------------------------------------------------------------------------------

class FakeTavily:
    def __init__(self, error=None):
        self.error = error

    def search(self, **kwargs):
        if self.error:
            raise self.error
        return {"results": [{"url": "https://www.aap.org/x", "title": "T", "raw_content": "page text"}]}


@pytest.fixture
def web(set_config, tmp_path):
    set_config({"WebSearch": {"SnapshotDirectory": str(tmp_path / "snaps"), "TrustedDomains": ["aap.org"]}})
    yield
    web_search_service.set_client(None)


def test_a_web_search_is_recorded_without_page_text(sink, web):
    web_search_service.set_client(FakeTavily())
    with telemetry.scope(item_id="ITEM-002", claim_id="ITEM-002-C1", agent="claim_judge"):
        web_search_service.search("zorvamycin dose infant")
    [i] = sink.items
    assert (i.kind, i.provider, i.agent, i.claim_id, i.status) == ("web_search", "Tavily", "claim_judge",
                                                                   "ITEM-002-C1", "ok")
    assert i.request["query"] == "zorvamycin dose infant" and i.request["domains"] == ["aap.org"]
    assert [r["url"] for r in i.response["results"]] == ["https://www.aap.org/x"]
    assert "page text" not in str(i.response)  # the text is in the snapshot, found by sha256


def test_a_failed_web_search_is_recorded(sink, web):
    web_search_service.set_client(FakeTavily(TimeoutError("tavily timeout")))
    with pytest.raises(TimeoutError):
        web_search_service.search("q", agent="library_currency_sweep")
    [i] = sink.items
    assert (i.agent, i.status, i.error_type) == ("library_currency_sweep", "failed", "TimeoutError")


# --- pipeline context ----------------------------------------------------------------------------

def test_pipeline_stages_tag_calls_with_their_item_even_in_worker_threads(sink):
    item = item_bank_service.get_item("ITEM-001")
    with ThreadPoolExecutor(max_workers=2) as pool:
        pool.submit(pipeline_item_review.blind_answer, item, "reviewer_a", UsageTracker(),
                    FakeAnthropic(claude_response("not json"))).result()
    [i] = sink.items
    assert (i.item_id, i.item_version, i.agent, i.status) == ("ITEM-001", item.version, "reviewer_a", "failed")
    assert telemetry.current_scope() == {}  # the scope ends with the stage


# --- runs ----------------------------------------------------------------------------------------

def test_a_run_totals_its_interactions(sink):
    telemetry.start_run("smoke-test")
    llm_clients.call_model(FakeAnthropic(claude_response("a", inp=10, out=5)), UsageTracker(), agent="x",
                           system="s", user="u")
    with pytest.raises(ModelRefusal):
        llm_clients.call_model(FakeAnthropic(claude_response("", stop_reason="refusal")), UsageTracker(),
                               agent="x", system="s", user="u")
    telemetry.end_run(1)
    [run] = sink.runs_ended
    assert (run.interactions, run.failed, run.input_tokens, run.status, run.exit_code) == (2, 1, 1010, "failed", 1)


def test_a_live_command_is_one_run_and_offline_commands_record_nothing(monkeypatch):
    cap = Capture()
    monkeypatch.setattr(telemetry, "configure", lambda: telemetry.add_sink(cap))
    args = types.SimpleNamespace(command="review-items", func=lambda a: 0)
    assert cli.run_command(args, ["review-items", "ITEM-001"]) == 0
    assert [r.command for r in cap.runs_ended] == ["review-items"] and cap.runs_ended[0].status == "ok"
    assert cap.runs_ended[0].arguments == "review-items ITEM-001"
    offline = types.SimpleNamespace(command="check-doses", func=lambda a: 0)
    assert cli.run_command(offline, ["check-doses", "--all"]) == 0 and len(cap.runs_started) == 1


def test_a_sink_switched_on_but_not_configured_stops_before_any_model_call(set_config):
    set_config({"Telemetry": {"AppInsights": {"Enabled": True}}, "ApplicationInsights": {"ConnectionString": "XXXX"}})
    called = []
    args = types.SimpleNamespace(command="review-items", func=lambda a: called.append(1) or 0)
    assert cli.run_command(args, ["review-items", "--all"]) == 2 and not called


# --- App Insights --------------------------------------------------------------------------------

def finished_interaction(**overrides):
    i = telemetry.Interaction(kind="tool_loop_turn", agent="claim_judge", provider="Foundry-Anthropic",
                              requested_model="claude-haiku-5-5", served_model="claude-haiku-5-5",
                              item_id="ITEM-001", claim_id="ITEM-001-C1", turn=1, loop_id="loop-1",
                              input_tokens=100, output_tokens=20, cost=0.001, latency_ms=12.0, stop="ok",
                              request={"system": "s", "user": SECRET}, response={"content": [{"text": SECRET}]},
                              **overrides)
    i.add_tool_call("t1", "search_library", {"query": SECRET}, {"text": SECRET}, telemetry.utcnow(), 3.0)
    return i


def test_app_insights_gets_genai_spans_with_metadata_and_never_item_text():
    exporter = InMemorySpanExporter()
    ai = telemetry_appinsights_service.AppInsightsSink(exporter)
    telemetry.add_sink(ai)
    run = telemetry.start_run("review-items")
    telemetry.emit(finished_interaction(run_id=run.run_id))
    failed = telemetry.Interaction(kind="model_call", agent="reviewer_b", provider="LiteLLM")
    failed.fail(ConnectionError("proxy 502"))
    telemetry.emit(failed)
    telemetry.end_run(0)
    ai.shutdown()
    spans = {s.name: s for s in exporter.get_finished_spans()}
    turn, tool, root = spans["chat claude-haiku-5-5"], spans["execute_tool search_library"], spans[
        "harm review run review-items"]
    assert turn.attributes["gen_ai.usage.input_tokens"] == 100 and turn.attributes["patient_harm.claim_id"] == "ITEM-001-C1"
    assert turn.attributes["patient_harm.run_id"] == run.run_id and turn.parent.span_id == root.context.span_id
    assert tool.parent.span_id == turn.context.span_id
    assert spans["chat LiteLLM"].status.status_code == StatusCode.ERROR
    for span in spans.values():  # no attribute anywhere carries item text
        assert not any("zorvamycin" in str(v) for v in span.attributes.values())


def test_app_insights_needs_a_real_connection_string(set_config):
    set_config({"Telemetry": {"AppInsights": {"Enabled": True}}, "ApplicationInsights": {"ConnectionString": ""}})
    with pytest.raises(telemetry.TelemetryConfigError):
        telemetry.configure()


# --- SQL Server ----------------------------------------------------------------------------------

def test_sql_rows_hold_the_full_record_and_content_only_when_allowed(set_config):
    rows = telemetry_sql_service.interaction_rows("PatientHarm", finished_interaction())
    (sql, params), (tool_sql, tool_params) = rows
    assert "[PatientHarm].[AiInteraction]" in sql and sql.count("?") == len(params)
    assert SECRET in params[-2] and SECRET in tool_params[-1] and "[PatientHarm].[AiToolCall]" in tool_sql
    set_config({"Telemetry": {"SqlServer": {"StoreContent": False}}})
    (_, params), (_, tool_params) = telemetry_sql_service.interaction_rows("PatientHarm", finished_interaction())
    assert params[-2:] == (None, None) and tool_params[-2:] == (None, None)
    assert params[2] == "tool_loop_turn" and params[16] == 100  # metadata kept


class FakeCursor:
    def __init__(self, log, fail):
        self.log, self.fail = log, fail

    def execute(self, sql, params):
        if self.fail:
            raise RuntimeError("login failed")
        self.log.append((sql.split("(")[0].strip(), params))


class FakeConn:
    def __init__(self, log, fail=False):
        self.log, self.fail, self.commits = log, fail, 0

    def cursor(self):
        return FakeCursor(self.log, self.fail)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


def test_the_sql_sink_writes_run_interactions_and_run_totals_in_order():
    log = []
    sql = telemetry_sql_service.SqlServerSink(lambda: FakeConn(log), "PatientHarm")
    telemetry.add_sink(sql)
    telemetry.start_run("smoke-test")
    telemetry.emit(finished_interaction())
    telemetry.end_run(0)
    sql.shutdown(5)
    assert [s for s, _ in log] == ["INSERT INTO [PatientHarm].[AiRun]", "INSERT INTO [PatientHarm].[AiInteraction]",
                                   "INSERT INTO [PatientHarm].[AiToolCall]", "UPDATE [PatientHarm].[AiRun] SET EndedAtUtc = ?, Status = ?, ExitCode = ?, InteractionCount = ?, FailedCount = ?, InputTokens = ?, OutputTokens = ?, CostUsd = ? WHERE RunId = ?"]
    assert (sql.written, sql.dropped) == (3, 0)


def test_a_database_that_is_down_drops_records_but_never_raises():
    connects = []
    sql = telemetry_sql_service.SqlServerSink(lambda: connects.append(1) or FakeConn([], fail=True), "PatientHarm",
                                              attempts=3, backoff=0)
    telemetry.add_sink(sql)
    telemetry.emit(finished_interaction())
    sql.shutdown(5)
    assert (sql.written, sql.dropped, len(connects)) == (0, 1, 3)  # a fresh connection for each attempt


def test_a_login_blip_is_retried_and_the_record_kept():
    log, connects = [], []

    def flaky():
        connects.append(1)
        if len(connects) == 1:
            raise RuntimeError("login timeout")
        return FakeConn(log)
    sql = telemetry_sql_service.SqlServerSink(flaky, "PatientHarm", backoff=0)
    telemetry.add_sink(sql)
    telemetry.emit(finished_interaction())
    sql.shutdown(5)
    assert (sql.written, sql.dropped, len(log)) == (1, 0, 2)


def test_sql_settings_fail_fast_and_fall_back_to_an_installed_driver(set_config, monkeypatch):
    import pyodbc

    set_config({"DatabaseServer": "db.test", "DatabaseName": "Tele", "DatabaseUserName": "u",
                "DatabasePassword": "p}w", "DatabaseDriver": "ODBC Driver 18 for SQL Server"})
    monkeypatch.setattr(pyodbc, "drivers", lambda: ["SQL Server", "ODBC Driver 17 for SQL Server"])
    cs = telemetry_sql_service.connection_string()
    assert "DRIVER={ODBC Driver 17 for SQL Server}" in cs and "SERVER=db.test,1433" in cs and "PWD={p}}w}" in cs
    set_config({"DatabaseServer": "XXXX"})
    with pytest.raises(telemetry.TelemetryConfigError, match="DatabaseServer"):
        telemetry_sql_service.connection_string()
    set_config({"Telemetry": {"SqlServer": {"Schema": "x; DROP TABLE y"}}})
    with pytest.raises(telemetry.TelemetryConfigError):
        telemetry_sql_service.schema()


def test_the_ddl_uses_the_configured_schema(set_config):
    set_config({"Telemetry": {"SqlServer": {"Schema": "Tele"}}})
    batches = telemetry_sql_service.ddl_batches()
    assert len(batches) == 7 and all("PatientHarm" not in b for b in batches)
    assert any("CREATE TABLE [Tele].[AiInteraction]" in b for b in batches)
