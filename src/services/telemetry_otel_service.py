"""OpenTelemetry span sink shared by the metadata-only telemetry services (App Insights, New Relic).

Why one shared class: both services must get exactly the same spans, built here from our own
Interaction records, never from auto-instrumentation. Auto-instrumentation and log export would
send URLs, log lines and request data that can carry item wording; item text must stay in
ABP-controlled stores (the full record is in SQL Server, services/telemetry_sql_service.py).
Each service module only supplies the exporter (and its own settings).

Spans carry metadata only: ids, models, tokens, latency, cost, status and sha256 hashes.
Attribute names follow the OpenTelemetry GenAI conventions (gen_ai.*); ours are patient_harm.*.
Each run is a root span, so a run's interactions group under one trace; an interaction's tool
calls are child spans of its turn. Error messages are optional per sink (error_messages): a
model or proxy error can quote what was sent, so an external service can be given the error
type only. record_request() is the web UI's request span (method, route template, status,
latency): no query values, form fields, client address or page content.
"""

import logging
import threading

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

from utils import telemetry
from utils.config_loader import config

logger = logging.getLogger(__name__)

SERVICE_NAME = "patient-harm"
MAX_ERROR_CHARS = 500
_OPERATION = {
    telemetry.KIND_MODEL_CALL: "chat",
    telemetry.KIND_TOOL_LOOP_TURN: "chat",
    telemetry.KIND_TOOL_LOOP: "invoke_agent",
    telemetry.KIND_WEB_SEARCH: "execute_tool",
}


def _ns(dt) -> int:
    return int(dt.timestamp() * 1_000_000_000)


def _clean(attrs: dict) -> dict:
    """OpenTelemetry attributes cannot be None."""
    return {k: v for k, v in attrs.items() if v is not None and v != ""}


def interaction_attributes(i: telemetry.Interaction, error_messages: bool = True) -> dict:
    """Span attributes for one interaction. Metadata only: no request, response or tool content."""
    return _clean({
        "gen_ai.operation.name": _OPERATION.get(i.kind, i.kind),
        "gen_ai.provider.name": i.provider.lower(),
        "gen_ai.agent.name": i.agent,
        "gen_ai.request.model": i.requested_model,
        "gen_ai.response.model": i.served_model,
        "gen_ai.request.max_tokens": i.max_tokens,
        "gen_ai.usage.input_tokens": i.input_tokens,
        "gen_ai.usage.output_tokens": i.output_tokens,
        "gen_ai.response.finish_reasons": [i.stop] if i.stop else None,
        "gen_ai.conversation.id": i.loop_id,
        "gen_ai.tool.name": "tavily_search" if i.kind == telemetry.KIND_WEB_SEARCH else None,
        "error.type": i.error_type,
        "patient_harm.interaction_id": i.interaction_id,
        "patient_harm.run_id": i.run_id,
        "patient_harm.kind": i.kind,
        "patient_harm.item_id": i.item_id,
        "patient_harm.item_version": i.item_version,
        "patient_harm.claim_id": i.claim_id,
        "patient_harm.turn": i.turn,
        "patient_harm.effort": i.effort,
        "patient_harm.status": i.status,
        "patient_harm.latency_ms": round(i.latency_ms or 0.0, 1),
        "patient_harm.cost_usd": round(i.cost, 6) if i.cost is not None else None,
        "patient_harm.prompt_sha256": i.prompt_sha256,
        "patient_harm.user_sha256": i.user_sha256,
        "patient_harm.tool_call_count": len(i.tool_calls) if i.tool_calls else None,
        "patient_harm.error_message": (i.error_message[:MAX_ERROR_CHARS]
                                        if i.error_message and error_messages else None),
    })


def run_attributes(run: telemetry.Run) -> dict:
    return _clean({
        "patient_harm.run_id": run.run_id,
        "patient_harm.command": run.command,
        "patient_harm.arguments": run.arguments[:1000],
        "patient_harm.host": run.host,
        "patient_harm.git_commit": run.git_commit,
        "patient_harm.environment": run.environment,
        "patient_harm.library_version": run.library_version,
        "patient_harm.status": run.status,
        "patient_harm.exit_code": run.exit_code,
        "patient_harm.interactions": run.interactions,
        "patient_harm.failed": run.failed,
        "gen_ai.usage.input_tokens": run.input_tokens,
        "gen_ai.usage.output_tokens": run.output_tokens,
        "patient_harm.cost_usd": round(run.cost, 6),
    })



def request_attributes(method: str, route: str, status_code: int, latency_ms: float) -> dict:
    return _clean({
        "http.request.method": method,
        "http.route": route,
        "http.response.status_code": status_code,
        "patient_harm.latency_ms": round(latency_ms, 1),
    })


class SpanSink:
    """A telemetry sink that turns runs and interactions into spans for one exporter."""

    def __init__(self, exporter=None, exporter_factory=None, service_name: str = SERVICE_NAME,
                 error_messages: bool = True):
        """Pass an exporter (tests), or a factory that builds one for our provider (some exporters,
        like Azure's, read the resource from the provider they are given, not the global one)."""
        resource = Resource.create({"service.name": service_name,
                                    "deployment.environment": str(config.get("EnvironmentName", "") or "")})
        self._provider = TracerProvider(resource=resource)
        exporter = exporter if exporter is not None else exporter_factory(self._provider)
        self._provider.add_span_processor(BatchSpanProcessor(exporter))
        self._tracer = self._provider.get_tracer("patient_harm.telemetry")
        self._lock = threading.Lock()
        self._run_span = None
        self.error_messages = error_messages

    def _parent(self):
        with self._lock:
            span = self._run_span
        return trace.set_span_in_context(span) if span is not None else None

    def start_run(self, run: telemetry.Run) -> None:
        span = self._tracer.start_span("harm review run %s" % run.command, kind=SpanKind.INTERNAL,
                                       start_time=_ns(run.started_at), attributes=run_attributes(run))
        with self._lock:
            self._run_span = span

    def end_run(self, run: telemetry.Run) -> None:
        with self._lock:
            span, self._run_span = self._run_span, None
        if span is None:
            return
        span.set_attributes(run_attributes(run))
        if run.status != "ok":
            span.set_status(Status(StatusCode.ERROR, run.status))
        span.end(end_time=_ns(run.ended_at or telemetry.utcnow()))

    def emit(self, i: telemetry.Interaction) -> None:
        start = _ns(i.started_at)
        end = start + int((i.latency_ms or 0.0) * 1_000_000)
        name = "%s %s" % (_OPERATION.get(i.kind, i.kind), i.requested_model or i.provider)
        span = self._tracer.start_span(name, context=self._parent(), kind=SpanKind.CLIENT, start_time=start,
                                       attributes=interaction_attributes(i, self.error_messages))
        if i.status != "ok":
            span.set_status(Status(StatusCode.ERROR, i.error_type or i.status))
        ctx = trace.set_span_in_context(span)
        for t in i.tool_calls:
            t_start = _ns(t.started_at)
            tool = self._tracer.start_span("execute_tool %s" % t.name, context=ctx, kind=SpanKind.INTERNAL,
                                           start_time=t_start, attributes=_clean({
                                               "gen_ai.operation.name": "execute_tool",
                                               "gen_ai.tool.name": t.name,
                                               "gen_ai.tool.call.id": t.tool_use_id,
                                               "patient_harm.interaction_id": i.interaction_id,
                                               "patient_harm.run_id": i.run_id,
                                               "patient_harm.tool_is_error": t.is_error,
                                               "patient_harm.latency_ms": round(t.latency_ms, 1)}))
            if t.is_error:
                tool.set_status(Status(StatusCode.ERROR, "tool error"))
            tool.end(end_time=t_start + int(t.latency_ms * 1_000_000))
        span.end(end_time=end)

    def record_request(self, method: str, route: str, status_code: int, latency_ms: float) -> None:
        end = telemetry.utcnow()
        end_ns = _ns(end)
        span = self._tracer.start_span("%s %s" % (method, route), kind=SpanKind.SERVER,
                                       start_time=end_ns - int(latency_ms * 1_000_000),
                                       attributes=request_attributes(method, route, status_code, latency_ms))
        if status_code >= 500:
            span.set_status(Status(StatusCode.ERROR, str(status_code)))
        span.end(end_time=end_ns)

    def shutdown(self, timeout: float = 30.0) -> None:
        self._provider.force_flush(int(timeout * 1000))
        self._provider.shutdown()
