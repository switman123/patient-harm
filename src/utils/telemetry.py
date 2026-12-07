"""Application telemetry: one record for every AI interaction, sent to every configured sink.

Why this exists: ABP needs to see every interaction with an AI service (what was asked, of
which model, what came back, what it cost, how long it took, and every failure), not only the
findings. All model and web traffic already passes through three choke points
(llm_clients.call_model, llm_clients.run_tool_loop, web_search_service.search), so they build an
Interaction here and emit() it; agents and pipelines only say which item and claim they are
working on (scope()).

Sinks (all off by default, switched on in config; configure() runs once in the entry point):
  - Application Insights (services/telemetry_appinsights_service.py): OpenTelemetry spans with
    the GenAI attributes. Metadata only (ids, models, tokens, latency, cost, status, hashes);
    never prompt, response or tool text, because item text must stay in ABP-controlled stores
    and App Insights is a shared monitoring service.
  - New Relic (services/telemetry_newrelic_service.py): the same spans over OTLP, with error
    types but not error messages unless allowed (a third-party service).
  - SQL Server (services/telemetry_sql_service.py): the complete record, including the full
    request and response text when Telemetry:SqlServer:StoreContent is true (the default).

Telemetry never stops a review: a sink that fails logs the error and the review goes on. A sink
that is switched on but cannot start (no connection string, no driver) raises
TelemetryConfigError before any model is called, like a missing API key.

Context: the run is process-wide (one CLI command is one run). The item and claim are a
contextvar set by scope(); worker functions set their own scope, so nothing has to be copied
across ThreadPoolExecutor threads.
"""

import contextlib
import contextvars
import hashlib
import json
import logging
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

KIND_MODEL_CALL = "model_call"
KIND_TOOL_LOOP_TURN = "tool_loop_turn"
KIND_TOOL_LOOP = "tool_loop"          # emitted only when a loop fails as a whole (out of turns)
KIND_WEB_SEARCH = "web_search"
MAX_ERROR_CHARS = 4000


class TelemetryConfigError(LLMConfigError):
    """A telemetry sink is switched on but cannot start. Aborts the run before any model call."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def sha256(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest() if text else ""


@dataclass
class ToolCallRecord:
    sequence: int
    tool_use_id: str
    name: str
    input: Any
    output: Any
    is_error: bool
    started_at: datetime
    latency_ms: float


@dataclass
class Interaction:
    kind: str
    agent: str
    provider: str
    interaction_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str | None = None
    requested_model: str = ""
    served_model: str = ""
    effort: str = ""
    max_tokens: int | None = None
    item_id: str | None = None
    item_version: int | None = None
    claim_id: str | None = None
    loop_id: str | None = None
    turn: int | None = None
    started_at: datetime = field(default_factory=utcnow)
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost: float | None = None
    stop: str = ""                    # ok | refusal | max_tokens | error, as the provider reported it
    status: str = "ok"                # ok | failed (any exception, refusal, truncation or bad output)
    error_type: str = ""
    error_message: str = ""
    prompt_sha256: str = ""           # sha256 of the system prompt (= the agent's prompt file hash)
    user_sha256: str = ""             # sha256 of the user message, to match calls without storing text
    request: Any = None               # content: kept only in sinks allowed to store it
    response: Any = None
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    _t0: float = field(default_factory=time.perf_counter, repr=False)

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000

    def fail(self, exc: BaseException) -> None:
        self.status = "failed"
        self.error_type = type(exc).__name__
        self.error_message = str(exc)[:MAX_ERROR_CHARS]
        if self.latency_ms is None:
            self.latency_ms = self.elapsed_ms()

    def add_tool_call(self, tool_use_id: str, name: str, input: Any, output: Any, started_at: datetime,
                      latency_ms: float) -> None:
        self.tool_calls.append(ToolCallRecord(
            sequence=len(self.tool_calls) + 1, tool_use_id=tool_use_id, name=name, input=input, output=output,
            is_error=bool(isinstance(output, dict) and output.get("isError")), started_at=started_at,
            latency_ms=latency_ms))

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("_t0", None)
        return d


@dataclass
class Run:
    run_id: str
    command: str
    arguments: str
    started_at: datetime
    host: str = ""
    git_commit: str = ""
    environment: str = ""
    library_version: str = ""
    ended_at: datetime | None = None
    status: str = "running"           # running | ok | failed (exit code != 0) | error (exception)
    exit_code: int | None = None
    interactions: int = 0
    failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0


# --- context ------------------------------------------------------------------------------------

_scope: contextvars.ContextVar[dict] = contextvars.ContextVar("telemetry_scope", default={})


@contextlib.contextmanager
def scope(**fields):
    """Tag interactions made inside this block: item_id, item_version, claim_id."""
    token = _scope.set({**_scope.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _scope.reset(token)


def current_scope() -> dict:
    return dict(_scope.get())


# --- sinks and run state ------------------------------------------------------------------------

_lock = threading.Lock()
_sinks: list = []
_run: Run | None = None


def sinks() -> list:
    with _lock:
        return list(_sinks)


def add_sink(sink) -> None:
    """Install a sink (an object with emit(interaction) and optional start_run/end_run/shutdown)."""
    with _lock:
        _sinks.append(sink)


def reset() -> None:
    """Drop every sink and the current run without flushing. Tests only."""
    global _run
    with _lock:
        _sinks.clear()
        _run = None


def store_content() -> bool:
    return bool(config.get("Telemetry:SqlServer:StoreContent", True))


def configure() -> None:
    """Start the sinks switched on in config. Call once, in the entry point, before start_run.

    Raises TelemetryConfigError when a switched-on sink cannot start.
    """
    if config.get("Telemetry:AppInsights:Enabled", False):
        from services import telemetry_appinsights_service

        add_sink(telemetry_appinsights_service.AppInsightsSink.from_config())
    if config.get("Telemetry:NewRelic:Enabled", False):
        from services import telemetry_newrelic_service

        add_sink(telemetry_newrelic_service.NewRelicSink.from_config())
    if config.get("Telemetry:SqlServer:Enabled", False):
        from services import telemetry_sql_service

        add_sink(telemetry_sql_service.SqlServerSink.from_config())
    logger.info("telemetry sinks: %s", ", ".join(type(s).__name__ for s in sinks()) or "none")


def _git_commit() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                             cwd=config.resolve_path("."))
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _library_version() -> str:
    try:
        from services import library_service

        return library_service.library_version()
    except Exception:  # noqa: BLE001 - a run record must not fail on a library problem
        return ""


def current_run() -> Run | None:
    with _lock:
        return _run


def start_run(command: str, arguments: str = "") -> Run:
    """Open the run every later interaction belongs to. One CLI command is one run."""
    global _run
    run = Run(run_id=str(uuid.uuid4()), command=command, arguments=arguments[:4000], started_at=utcnow(),
              host=socket.gethostname(), git_commit=_git_commit(),
              environment=str(config.get("EnvironmentName", "") or ""), library_version=_library_version())
    with _lock:
        _run = run
    _each_sink("start_run", run)
    logger.info("telemetry run %s started (%s)", run.run_id, command)
    return run


def end_run(exit_code: int | None = None, error: BaseException | None = None) -> None:
    global _run
    with _lock:
        run, _run = _run, None
    if run is None:
        return
    run.ended_at = utcnow()
    run.exit_code = exit_code
    run.status = "error" if error is not None else ("ok" if exit_code == 0 else "failed")
    _each_sink("end_run", run)
    logger.info("telemetry run %s %s: %d interactions, %d failed, $%.4f", run.run_id, run.status,
                run.interactions, run.failed, run.cost)


def shutdown(timeout: float = 30.0) -> None:
    """Flush and stop every sink. Call once at process exit."""
    for sink in sinks():
        fn = getattr(sink, "shutdown", None)
        if fn is None:
            continue
        try:
            fn(timeout)
        except Exception:  # noqa: BLE001 - telemetry never stops the program
            logger.exception("telemetry sink %s failed to shut down", type(sink).__name__)
    with _lock:
        _sinks.clear()


def _each_sink(method: str, payload) -> None:
    for sink in sinks():
        fn = getattr(sink, method, None)
        if fn is None:
            continue
        try:
            fn(payload)
        except Exception:  # noqa: BLE001 - telemetry never stops a review
            logger.exception("telemetry sink %s.%s failed", type(sink).__name__, method)


# --- interactions -------------------------------------------------------------------------------

def begin(kind: str, *, agent: str, provider: str, **fields) -> Interaction:
    """A new Interaction tagged with the current run and scope. Fill it in, then emit() it."""
    run = current_run()
    tags = {k: v for k, v in current_scope().items() if k in ("item_id", "item_version", "claim_id")}
    return Interaction(kind=kind, agent=agent, provider=provider, run_id=run.run_id if run else None,
                       **tags, **fields)


def emit(interaction: Interaction) -> None:
    """Send a finished interaction to every sink. Never raises."""
    if interaction.latency_ms is None:
        interaction.latency_ms = interaction.elapsed_ms()
    with _lock:
        if _run is not None:
            _run.interactions += 1
            _run.failed += interaction.status != "ok"
            _run.input_tokens += interaction.input_tokens or 0
            _run.output_tokens += interaction.output_tokens or 0
            _run.cost += interaction.cost or 0.0
    _each_sink("emit", interaction)


def to_json(value: Any) -> str | None:
    """JSON text for a content column; SDK objects and dates become strings."""
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=lambda o: o.isoformat() if isinstance(o, datetime)
                      else getattr(o, "__dict__", str(o)))


def content_blocks(blocks) -> list[dict]:
    """Plain dicts for Messages API content blocks (text, tool_use, thinking), for the record."""
    out = []
    for b in blocks or []:
        d = {"type": getattr(b, "type", "")}
        for attr in ("text", "thinking", "id", "name", "input"):
            if hasattr(b, attr):
                d[attr] = getattr(b, attr)
        out.append(d)
    return out
