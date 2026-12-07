"""New Relic: the same metadata-only spans as App Insights, less error text, and web request spans."""

import types

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import main_harm_review_cli as cli
from services import telemetry_newrelic_service as nr
from services.telemetry_otel_service import SpanSink
from utils import telemetry
from utils.config_loader import config

SECRET = "A 9-month-old with zorvamycin 600 mg"  # stands in for exam item text
KEY = "0123456789abcdef0123456789abcdef0123NRAL"
REVIEW = "11111111-1111-1111-1111-111111111111"


def interaction(**overrides):
    i = telemetry.Interaction(kind="model_call", agent="reviewer_a", provider="Foundry-Anthropic",
                              requested_model="claude-haiku-5-5", served_model="claude-haiku-5-5", item_id="ITEM-001",
                              input_tokens=100, output_tokens=20, cost=0.001, latency_ms=12.0, stop="ok",
                              request={"user": SECRET}, response={"content": [{"text": SECRET}]}, **overrides)
    return i


def test_the_endpoint_follows_the_region_or_an_explicit_url(set_config):
    assert nr.endpoint() == "https://otlp.nr-data.net:4318/v1/traces"
    set_config({"Telemetry": {"NewRelic": {"Region": "eu"}}})
    assert nr.endpoint() == "https://otlp.eu01.nr-data.net:4318/v1/traces"
    set_config({"Telemetry": {"NewRelic": {"Endpoint": "https://otlp.example.invalid:4318/"}}})
    assert nr.endpoint() == "https://otlp.example.invalid:4318/v1/traces"
    set_config({"Telemetry": {"NewRelic": {"Endpoint": "http://plain.invalid"}}})
    with pytest.raises(telemetry.TelemetryConfigError):
        nr.endpoint()
    set_config({"Telemetry": {"NewRelic": {"Region": "APAC"}}})
    with pytest.raises(telemetry.TelemetryConfigError):
        nr.endpoint()


def test_a_switched_on_sink_needs_a_real_license_key_and_stops_the_run_otherwise(set_config):
    set_config({"Telemetry": {"NewRelic": {"Enabled": True}}, "NewRelic": {"LicenseKey": "XXXX"}})
    with pytest.raises(telemetry.TelemetryConfigError):
        telemetry.configure()
    called = []
    args = types.SimpleNamespace(command="review-items", func=lambda a: called.append(1) or 0)
    assert cli.run_command(args, ["review-items", "--all"]) == 2 and not called


def test_the_exporter_sends_the_key_as_the_api_key_header_to_the_region(set_config, monkeypatch):
    from opentelemetry.exporter.otlp.proto.http import trace_exporter

    built = {}

    class FakeExporter(InMemorySpanExporter):
        def __init__(self, **kw):
            super().__init__()
            built.update(kw)

    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", FakeExporter)
    set_config({"Telemetry": {"NewRelic": {"Enabled": True, "Region": "EU"}}, "NewRelic": {"LicenseKey": KEY}})
    telemetry.configure()
    [sink] = telemetry.sinks()
    assert isinstance(sink, nr.NewRelicSink) and sink.error_messages is False
    assert built["headers"] == {"api-key": KEY} and built["endpoint"].startswith("https://otlp.eu01.nr-data.net")
    sink.shutdown(1)


def test_the_license_key_is_masked_in_the_stored_config(set_config):
    set_config({"NewRelic": {"LicenseKey": KEY}})
    assert config.redacted()["NewRelic"]["LicenseKey"] == "***"


def test_new_relic_gets_metadata_and_error_types_but_no_item_text_or_error_messages():
    exporter = InMemorySpanExporter()
    sink = nr.NewRelicSink(exporter, service_name="patient-harm", error_messages=False)
    telemetry.add_sink(sink)
    run = telemetry.start_run("review-items")
    telemetry.emit(interaction(run_id=run.run_id))
    failed = telemetry.Interaction(kind="model_call", agent="reviewer_b", provider="LiteLLM")
    failed.fail(RuntimeError("proxy said: %s" % SECRET))
    telemetry.emit(failed)
    telemetry.end_run(0)
    sink.shutdown()
    spans = {s.name: s for s in exporter.get_finished_spans()}
    ok, bad = spans["chat claude-haiku-5-5"], spans["chat LiteLLM"]
    assert ok.attributes["gen_ai.usage.input_tokens"] == 100 and ok.attributes["patient_harm.run_id"] == run.run_id
    assert bad.attributes["error.type"] == "RuntimeError" and "patient_harm.error_message" not in bad.attributes
    for span in spans.values():
        assert not any("zorvamycin" in str(v) for v in span.attributes.values())


def test_app_insights_still_gets_error_messages():
    exporter = InMemorySpanExporter()
    sink = SpanSink(exporter)
    failed = telemetry.Interaction(kind="model_call", agent="reviewer_b", provider="LiteLLM")
    failed.fail(RuntimeError("proxy 504"))
    sink.emit(failed)
    sink.shutdown()
    [span] = exporter.get_finished_spans()
    assert "proxy 504" in span.attributes["patient_harm.error_message"]


def test_web_requests_become_spans_with_the_route_template_only(monkeypatch):
    from api import app
    from services import decision_service
    from test_web import detail

    monkeypatch.setattr(decision_service, "review_detail", lambda rid, with_interactions=False: detail())
    exporter = InMemorySpanExporter()
    sink = SpanSink(exporter, service_name="patient-harm-web")
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    app.state.apm = sink
    try:
        assert client.get("/reviews/%s?recorded=x" % REVIEW).status_code == 200
        assert client.get("/nowhere").status_code == 404
    finally:
        app.state.apm = None
    sink.shutdown()
    spans = {s.name: s for s in exporter.get_finished_spans()}
    page = spans["GET /reviews/{review_id}"]
    assert page.attributes["http.response.status_code"] == 200 and "GET unmatched" in spans
    for span in spans.values():
        assert not any(REVIEW in str(v) or "recorded" in str(v) for v in span.attributes.values())


def test_web_apm_follows_the_new_relic_switch(set_config):
    assert not nr.web_apm_enabled()
    set_config({"Telemetry": {"NewRelic": {"Enabled": True}}})
    assert nr.web_apm_enabled() and nr.service_name(web=True) == "patient-harm-web"
    set_config({"Telemetry": {"NewRelic": {"Enabled": True, "WebApm": False}}})
    assert not nr.web_apm_enabled()
