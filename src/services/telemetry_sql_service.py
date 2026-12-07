"""SQL Server sink for utils/telemetry.py: the complete record of every AI interaction.

Why a background writer: inserts go over the network to a shared server, and a review must
neither wait on them nor fail because of them. emit() only puts the record on a queue; one
daemon thread owns the connection (pyodbc connections are not thread-safe), writes each
interaction and its tool calls in one transaction, and retries with a fresh connection and a
short backoff (Telemetry:SqlServer:WriteAttempts, default 3; the dev server drops the odd
login) before it logs and drops a record. shutdown() drains the queue (bounded by a timeout) at process exit.

This is the only store that holds content: with Telemetry:SqlServer:StoreContent true (the
default) the full request, response and tool input/output go in the *Json columns; false leaves
them NULL. Tables: references/sql/telemetry_tables.sql, in schema Telemetry:SqlServer:Schema
(default PatientHarm), created by the `db-setup` (or `telemetry-setup`) command. The connection
comes from services/sqlserver_service.py (top-level Database* settings).
"""

import logging
import queue
import threading
import time
from pathlib import Path

from services import sqlserver_service
from utils import telemetry
from utils.config_loader import config

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA = "PatientHarm"
APP = "patient-harm telemetry"
DEFAULT_QUEUE_SIZE = 10000
DEFAULT_WRITE_ATTEMPTS = 3
BACKOFF_SECONDS = 2.0
# The repo copy (references/ is not in the Docker image; run telemetry-setup from a checkout).
DDL_FILE = Path(__file__).resolve().parents[2] / "references" / "sql" / "telemetry_tables.sql"
_STOP = object()


def schema() -> str:
    try:
        return sqlserver_service.identifier(config.get("Telemetry:SqlServer:Schema", DEFAULT_SCHEMA),
                                            "Telemetry:SqlServer:Schema")
    except sqlserver_service.DatabaseConfigError as exc:
        raise telemetry.TelemetryConfigError(str(exc)) from exc


def connection_string() -> str:
    """ODBC connection string (services/sqlserver_service.py). Contains the password: never log it."""
    try:
        return sqlserver_service.connection_string(APP)
    except sqlserver_service.DatabaseConfigError as exc:
        raise telemetry.TelemetryConfigError(str(exc)) from exc


def connect():
    return sqlserver_service.connect(APP)


def ddl_batches() -> list[str]:
    """The DDL script split on GO lines, with the configured schema name."""
    return sqlserver_service.ddl_batches(DDL_FILE, schema())


def create_tables() -> None:
    """Run the DDL (idempotent). Needs CREATE SCHEMA / CREATE TABLE permission."""
    sqlserver_service.run_ddl(DDL_FILE, schema())


# --- rows ------------------------------------------------------------------------------------------

def _naive(dt):
    return dt.replace(tzinfo=None) if dt is not None else None


def _content(value) -> str | None:
    return telemetry.to_json(value) if telemetry.store_content() else None


def run_insert(s: str, run: telemetry.Run) -> tuple[str, tuple]:
    return ("INSERT INTO [%s].[AiRun] (RunId, Command, Arguments, StartedAtUtc, Status, HostName, GitCommit, "
            "EnvironmentName, LibraryVersion) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)" % s,
            (run.run_id, run.command, run.arguments, _naive(run.started_at), run.status, run.host,
             run.git_commit or None, run.environment or None, run.library_version or None))


def run_update(s: str, run: telemetry.Run) -> tuple[str, tuple]:
    return ("UPDATE [%s].[AiRun] SET EndedAtUtc = ?, Status = ?, ExitCode = ?, InteractionCount = ?, FailedCount = ?, "
            "InputTokens = ?, OutputTokens = ?, CostUsd = ? WHERE RunId = ?" % s,
            (_naive(run.ended_at), run.status, run.exit_code, run.interactions, run.failed, run.input_tokens,
             run.output_tokens, round(run.cost, 6), run.run_id))


def interaction_rows(s: str, i: telemetry.Interaction) -> list[tuple[str, tuple]]:
    rows = [("INSERT INTO [%s].[AiInteraction] (InteractionId, RunId, Kind, Agent, Provider, RequestedModel, "
             "ServedModel, Effort, MaxTokens, ItemId, ItemVersion, ClaimId, LoopId, Turn, StartedAtUtc, LatencyMs, "
             "InputTokens, OutputTokens, CostUsd, StopReason, Status, ErrorType, ErrorMessage, PromptSha256, "
             "UserSha256, RequestJson, ResponseJson) VALUES (%s)" % (s, ", ".join("?" * 27)),
             (i.interaction_id, i.run_id, i.kind, i.agent, i.provider, i.requested_model or None,
              i.served_model or None, i.effort or None, i.max_tokens, i.item_id, i.item_version, i.claim_id,
              i.loop_id, i.turn, _naive(i.started_at), i.latency_ms, i.input_tokens, i.output_tokens,
              round(i.cost, 6) if i.cost is not None else None, i.stop or None, i.status, i.error_type or None,
              i.error_message or None, i.prompt_sha256 or None, i.user_sha256 or None,
              _content(i.request), _content(i.response)))]
    for t in i.tool_calls:
        rows.append(("INSERT INTO [%s].[AiToolCall] (InteractionId, Sequence, ToolUseId, ToolName, IsError, "
                     "StartedAtUtc, LatencyMs, InputJson, OutputJson) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)" % s,
                     (i.interaction_id, t.sequence, t.tool_use_id, t.name, t.is_error, _naive(t.started_at),
                      t.latency_ms, _content(t.input), _content(t.output))))
    return rows


# --- sink ------------------------------------------------------------------------------------------

class SqlServerSink:
    def __init__(self, connect_fn, schema_name: str, queue_size: int = DEFAULT_QUEUE_SIZE,
                 attempts: int = DEFAULT_WRITE_ATTEMPTS, backoff: float = BACKOFF_SECONDS):
        self._connect = connect_fn
        self._attempts, self._backoff = max(1, attempts), backoff
        self._schema = schema_name
        self._queue: queue.Queue = queue.Queue(maxsize=queue_size)
        self._conn = None
        self.written = 0
        self.dropped = 0
        self._thread = threading.Thread(target=self._loop, name="telemetry-sql", daemon=True)
        self._thread.start()

    @classmethod
    def from_config(cls) -> "SqlServerSink":
        try:
            import pyodbc  # noqa: F401
        except ImportError as exc:
            raise telemetry.TelemetryConfigError("Telemetry:SqlServer:Enabled is true but pyodbc is not installed") from exc
        connection_string()  # fail fast on missing settings or driver, before any model call
        return cls(connect, schema(), int(config.get("Telemetry:SqlServer:QueueSize", DEFAULT_QUEUE_SIZE)),
                   int(config.get("Telemetry:SqlServer:WriteAttempts", DEFAULT_WRITE_ATTEMPTS)))

    def _put(self, statements: list[tuple[str, tuple]], label: str) -> None:
        try:
            self._queue.put_nowait((statements, label))
        except queue.Full:
            self.dropped += 1
            logger.error("telemetry SQL queue full; dropped %s", label)

    def start_run(self, run: telemetry.Run) -> None:
        self._put([run_insert(self._schema, run)], "run %s start" % run.run_id)

    def end_run(self, run: telemetry.Run) -> None:
        self._put([run_update(self._schema, run)], "run %s end" % run.run_id)

    def emit(self, i: telemetry.Interaction) -> None:
        self._put(interaction_rows(self._schema, i), "interaction %s (%s %s)" % (i.interaction_id, i.kind, i.agent))

    def _write(self, statements: list[tuple[str, tuple]]) -> None:
        if self._conn is None:
            self._conn = self._connect()
        cur = self._conn.cursor()
        try:
            for sql, params in statements:
                cur.execute(sql, params)
            self._conn.commit()
        except Exception:
            try:
                self._conn.rollback()
            except Exception:  # noqa: BLE001 - the connection may already be gone
                pass
            raise

    def _loop(self) -> None:
        while True:
            entry = self._queue.get()
            try:
                if entry is _STOP:
                    return
                statements, label = entry
                for attempt in range(1, self._attempts + 1):
                    try:
                        self._write(statements)
                        self.written += 1
                        break
                    except Exception as exc:  # noqa: BLE001 - telemetry never stops a review
                        self._close()
                        if attempt == self._attempts:
                            self.dropped += 1
                            logger.error("telemetry SQL write failed %d times; dropped %s: %s: %s", attempt,
                                         label, type(exc).__name__, exc)
                        else:
                            logger.warning("telemetry SQL write failed (attempt %d): %s; retrying",
                                           attempt, type(exc).__name__)
                            time.sleep(self._backoff * attempt)
            finally:
                self._queue.task_done()

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def shutdown(self, timeout: float = 30.0) -> None:
        try:
            self._queue.put(_STOP, timeout=timeout)
        except queue.Full:
            logger.error("telemetry SQL queue still full at shutdown; unwritten records are lost")
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.error("telemetry SQL writer did not finish within %.0fs; %d record(s) not written",
                         timeout, self._queue.qsize())
        self._close()
        logger.info("telemetry SQL: %d written, %d dropped", self.written, self.dropped)
