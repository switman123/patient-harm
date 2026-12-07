"""The one place that opens SQL Server connections (telemetry and the results store share it).

Why a module of its own: both stores write to the same database with the same top-level Database*
settings, and the driver choice, the encryption settings and the password escaping must not drift
between two copies. The connection string contains the password, so nothing here logs it.

DatabaseDriver falls back to the newest installed "ODBC Driver NN for SQL Server" with one warning
when the configured one is missing. Settings that are missing or still XXXX placeholders raise
DatabaseConfigError, which callers turn into their own config error so the CLI stops before any
model call.
"""

import logging
import re
import time
from pathlib import Path

from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"
DEFAULT_PORT = 1433
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_warned_drivers: set[str] = set()


class DatabaseConfigError(LLMConfigError):
    """The database settings are missing, placeholders, or name no installed driver."""


def identifier(name, key: str) -> str:
    """A schema name that is safe to put in [brackets] in SQL text."""
    if not isinstance(name, str) or not _IDENTIFIER.match(name):
        raise DatabaseConfigError("%s %r is not a plain SQL identifier" % (key, name))
    return name


def driver() -> str:
    import pyodbc

    wanted = config.get("DatabaseDriver", DEFAULT_DRIVER)
    installed = pyodbc.drivers()
    if wanted in installed:
        return wanted
    versions = sorted((int(m.group(1)), d) for d in installed if (m := re.match(r"ODBC Driver (\d+) for SQL Server$", d)))
    if not versions:
        raise DatabaseConfigError("ODBC driver %r is not installed and no other 'ODBC Driver NN for SQL Server' is "
                                  "(installed: %s)" % (wanted, ", ".join(installed) or "none"))
    if wanted not in _warned_drivers:
        _warned_drivers.add(wanted)
        logger.warning("ODBC driver %r is not installed; using %r", wanted, versions[-1][1])
    return versions[-1][1]


def _setting(key: str) -> str:
    value = config.get(key, "")
    if value is None or not str(value).strip() or "XXXX" in str(value):
        raise DatabaseConfigError("%s is missing or a placeholder in config.json" % key)
    return str(value).strip()


def connection_string(app: str = "patient-harm") -> str:
    """ODBC connection string from the top-level Database* settings. Contains the password: never log it."""
    parts = ["DRIVER={%s}" % driver(),
             "SERVER=%s,%s" % (_setting("DatabaseServer"), config.get("DatabasePort", DEFAULT_PORT)),
             "DATABASE=%s" % _setting("DatabaseName"),
             "Encrypt=yes",
             "TrustServerCertificate=%s" % ("yes" if config.get("DatabaseTrustServerCertificate", True) else "no"),
             "APP=%s" % app]
    auth = str(config.get("DatabaseAuth", "sql")).strip().lower()
    if auth == "sql":
        parts += ["UID=%s" % _setting("DatabaseUserName"), "PWD={%s}" % _setting("DatabasePassword").replace("}", "}}")]
    elif auth in ("windows", "integrated"):
        parts.append("Trusted_Connection=yes")
    else:
        raise DatabaseConfigError("DatabaseAuth must be 'sql' or 'windows', got %r" % auth)
    return ";".join(parts)


def connect(app: str = "patient-harm"):
    import pyodbc

    return pyodbc.connect(connection_string(app), timeout=int(config.get("DatabaseTimeoutSeconds", 15)))


def connect_with_retry(app: str = "patient-harm", attempts: int | None = None, backoff: float = 2.0):
    """connect(), retried: the dev server drops the odd login (DatabaseConnectAttempts, default 3).
    Settings errors are not retried; the last connection error is raised."""
    attempts = max(1, int(attempts or config.get("DatabaseConnectAttempts", 3)))
    for attempt in range(1, attempts + 1):
        try:
            return connect(app)
        except DatabaseConfigError:
            raise
        except Exception as exc:  # noqa: BLE001 - pyodbc.Error and friends; re-raised on the last attempt
            if attempt == attempts:
                raise
            logger.warning("database connection failed (attempt %d): %s; retrying", attempt, type(exc).__name__)
            time.sleep(backoff * attempt)


def ddl_batches(path: Path, schema_name: str) -> list[str]:
    """A DDL script split on GO lines, with [PatientHarm] replaced by the configured schema."""
    text = path.read_text(encoding="utf-8").replace("PatientHarm", schema_name)
    return [b.strip() for b in re.split(r"^\s*GO\s*$", text, flags=re.M | re.I) if b.strip()]


_CREATE_TABLE = re.compile(r"CREATE\s+TABLE\s+\[PatientHarm\]\.\[([A-Za-z0-9_]+)\]", re.I)


class SchemaNotOurs(DatabaseConfigError):
    """The target schema holds tables this project did not create (a shared database)."""


def owned_tables(ddl_dir: Path) -> set[str]:
    """Every table any of this project's DDL scripts creates."""
    return {m for p in ddl_dir.glob("*.sql") for m in _CREATE_TABLE.findall(p.read_text(encoding="utf-8"))}


def check_schema_is_ours(cur, schema_name: str, owned: set[str]) -> None:
    """Refuse to set up in a schema that already holds other tables (dbo, or another team's
    schema): this project's rows must never mix with other applications' data in the shared
    database, and its tables must never land beside theirs."""
    cur.execute("SELECT t.name FROM sys.tables t WHERE t.schema_id = SCHEMA_ID(?)", schema_name)
    foreign = sorted(r[0] for r in cur.fetchall() if r[0] not in owned)
    if foreign:
        raise SchemaNotOurs(
            "schema [%s] already holds %d table(s) this project did not create (e.g. %s); its tables "
            "must live in a schema of their own. Set Telemetry:SqlServer:Schema / ResultsStore:Schema "
            "to an unused name." % (schema_name, len(foreign), ", ".join(foreign[:5])))


def run_ddl(path: Path, schema_name: str, app: str = "patient-harm setup") -> None:
    """Run an idempotent DDL script. Needs CREATE SCHEMA / CREATE TABLE permission."""
    with connect(app) as conn:
        cur = conn.cursor()
        check_schema_is_ours(cur, schema_name, owned_tables(path.parent))
        for batch in ddl_batches(path, schema_name):
            cur.execute(batch)
        conn.commit()
