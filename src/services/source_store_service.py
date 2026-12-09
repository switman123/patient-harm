"""Fetched sources and item-to-source links in SQL Server (build step 7c).

Why SQL and not the library JSON: the synthetic library is a handful of curated files; the item
bank cites about 13,000 distinct sources, fetched by code and not yet curated. Both tables are
append-only (references/sql/library_tables.sql): a refetch adds a row, so what a judge was shown
can always be found again by its TextSha256. The latest row per SourceKey is current.

An unwritable store stops `library-intake` before anything is fetched (`check_writable`). Intake is
safe to re-run: sources whose latest row is ok, partial or not_found are not fetched again unless
asked; failed ones, and partial ones marked RetryNextRun (a request failed part way), are retried.

Reviews read them back per item (`item_sources`, step 7c-2) when `Library:UseFetchedSources` is true:
the item's citations from its latest intake run, each with the latest row for its source.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from schemas.library_schema import FetchedSource
from services import sqlserver_service
from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA = "PatientHarm"
APP = "patient-harm library"
DDL_FILE = Path(__file__).resolve().parents[2] / "references" / "sql" / "library_tables.sql"
DONE = ("ok", "partial", "not_found")
_DOC_COLUMNS = ("SourceDocumentId", "SourceKey", "Kind", "Pmid", "Pmcid", "Doi", "Url", "Title", "Journal",
                "PublishedYear", "PublicationTypesJson", "FetchStatus", "FetchProblem", "TextKind", "[Text]",
                "TextSha256", "TextChars", "License", "AuthorityLevel", "CurationStatus", "RetrievedFrom",
                "RetrievedAtUtc", "RunId", "RetryNextRun", "SameSourceAs")
_LINK_COLUMNS = ("ItemId", "ItemVersion", "Seq", "SourceKey", "Kind", "[Plan]", "Why", "CitationText", "RunId",
                 "LinkedAtUtc")


def use_fetched_sources() -> bool:
    """Whether reviews offer the judge the item's own fetched references (needs SQL Server)."""
    return bool(config.get("Library:UseFetchedSources", False))


_ITEM_SOURCES_SQL = """
WITH l AS (
    SELECT Seq, SourceKey, Kind, CitationText FROM [{s}].[ItemSourceLink]
    WHERE ItemId = ? AND ItemVersion = ?
      AND LinkedAtUtc = (SELECT MAX(LinkedAtUtc) FROM [{s}].[ItemSourceLink] WHERE ItemId = ? AND ItemVersion = ?)
), d AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY SourceKey ORDER BY RetrievedAtUtc DESC) AS n
    FROM [{s}].[SourceDocument] WHERE SourceKey IN (SELECT SourceKey FROM l)
)
SELECT l.Seq, l.SourceKey, COALESCE(d.Kind, l.Kind), l.CitationText, CONVERT(NVARCHAR(36), d.SourceDocumentId),
       d.Title, d.Journal, d.PublishedYear, d.Pmid, d.Pmcid, d.Doi, d.Url, d.PublicationTypesJson, d.FetchStatus,
       d.FetchProblem, d.TextKind, d.[Text], d.TextSha256, d.License, d.AuthorityLevel, d.CurationStatus,
       d.RetrievedAtUtc, d.SameSourceAs
FROM l LEFT JOIN d ON d.SourceKey = l.SourceKey AND d.n = 1
ORDER BY l.Seq
"""


def fetched_source(row: tuple) -> FetchedSource:
    (seq, key, kind, citation, doc_id, title, journal, year, pmid, pmcid, doi, url, types, status, problem,
     text_kind, text, sha, lic, level, curation, retrieved, same_as) = row
    return FetchedSource(seq=seq, key=key, kind=kind or "", citation_text=citation or "", source_document_id=doc_id,
                         title=title or "", journal=journal or "", year=year, pmid=pmid, pmcid=pmcid, doi=doi, url=url,
                         publication_types=json.loads(types) if types else [], fetch_status=status,
                         fetch_problem=problem, text_kind=text_kind, text=text or "", text_sha256=sha, license=lic,
                         authority_level=level or 6, curation_status=curation or "uncurated",
                         retrieved_at=retrieved.isoformat() if retrieved else None, same_as=same_as)


class SourceStoreConfigError(LLMConfigError):
    """The library tables cannot be used (settings, permissions, or db-setup not run)."""


def schema() -> str:
    default = config.get("ResultsStore:Schema", config.get("Telemetry:SqlServer:Schema", DEFAULT_SCHEMA))
    try:
        return sqlserver_service.identifier(config.get("Library:SqlServer:Schema", default), "Library:SqlServer:Schema")
    except sqlserver_service.DatabaseConfigError as exc:
        raise SourceStoreConfigError(str(exc)) from exc


def create_tables() -> None:
    sqlserver_service.run_ddl(DDL_FILE, schema())


def _naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def doc_row(doc: dict, run_id: str | None) -> tuple:
    """One SourceDocument row from an intake record (see pipelines/pipeline_library_intake.py)."""
    return (str(uuid.uuid4()), doc["key"], doc["kind"], doc.get("pmid"), doc.get("pmcid"), doc.get("doi"),
            (doc.get("url") or None), (doc.get("title") or None), (doc.get("journal") or None), doc.get("year"),
            json.dumps(doc.get("publication_types") or [], ensure_ascii=False), doc["status"],
            (doc.get("problem") or None), doc.get("text_kind"), doc.get("text"), doc.get("text_sha256"),
            len(doc["text"]) if doc.get("text") else None, (doc.get("license") or None), 6, "uncurated",
            doc.get("retrieved_from"), _naive(doc["retrieved_at"]), run_id, 1 if doc.get("retry") else 0,
            doc.get("same_as"))


def link_row(source, seq: int, item_version: int, run_id: str | None, linked_at: datetime) -> tuple:
    return (source.item_id, item_version, seq, source.key, source.kind, source.plan, source.why[:1000],
            source.text, run_id, _naive(linked_at))


class SourceStore:
    def __init__(self, connect_fn=None, schema_name: str | None = None):
        self._connect = connect_fn or (lambda: sqlserver_service.connect_with_retry(APP))
        self.schema = schema_name or schema()

    def _rows(self, sql: str, params: list) -> list[tuple]:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(sql, *params)
            return [tuple(r) for r in cur.fetchall()]

    def check_writable(self) -> None:
        """Both tables exist and can be read; stops intake before any fetch otherwise."""
        try:
            for table in ("SourceDocument", "ItemSourceLink"):
                self._rows("SELECT TOP 0 * FROM [%s].[%s]" % (self.schema, table), [])
        except Exception as exc:  # noqa: BLE001 - any database error means intake cannot record what it fetches
            raise SourceStoreConfigError("library tables unavailable (%s: %s); run db-setup"
                                         % (type(exc).__name__, exc)) from exc

    def latest_status(self, keys: list[str]) -> dict[str, str]:
        """FetchStatus of the latest row for each key that has one ('retry' when it is marked RetryNextRun)."""
        out = {}
        for start in range(0, len(keys), 1000):
            part = keys[start:start + 1000]
            sql = ("SELECT SourceKey, CASE WHEN RetryNextRun = 1 THEN 'retry' ELSE FetchStatus END FROM "
                   "(SELECT SourceKey, FetchStatus, RetryNextRun, ROW_NUMBER() OVER "
                   "(PARTITION BY SourceKey ORDER BY RetrievedAtUtc DESC) AS n FROM [%s].[SourceDocument] "
                   "WHERE SourceKey IN (%s)) x WHERE n = 1" % (self.schema, ", ".join("?" * len(part))))
            out.update(dict(self._rows(sql, part)))
        return out

    def item_sources(self, item_id: str, item_version: int) -> list[FetchedSource]:
        """The item's citations from its latest intake run, each with its source's latest row.
        Empty when intake has not run for this item version."""
        sql = _ITEM_SOURCES_SQL.format(s=self.schema)
        try:
            rows = self._rows(sql, [item_id, item_version, item_id, item_version])
        except Exception as exc:  # noqa: BLE001 - a review must not silently lose the item's sources
            raise SourceStoreConfigError("fetched sources for %s v%d could not be read (%s: %s)"
                                         % (item_id, item_version, type(exc).__name__, exc)) from exc
        return [fetched_source(r) for r in rows]

    def _insert(self, table: str, columns: tuple, rows: list[tuple]) -> None:
        if not rows:
            return
        sql = "INSERT INTO [%s].[%s] (%s) VALUES (%s)" % (self.schema, table, ", ".join(columns),
                                                          ", ".join("?" * len(columns)))
        with self._connect() as conn:
            cur = conn.cursor()
            cur.fast_executemany = False  # nvarchar(max) text; fast mode truncates on some drivers
            for start in range(0, len(rows), 500):
                cur.executemany(sql, rows[start:start + 500])
            conn.commit()

    def add_documents(self, rows: list[tuple]) -> None:
        self._insert("SourceDocument", _DOC_COLUMNS, rows)

    def add_links(self, rows: list[tuple]) -> None:
        self._insert("ItemSourceLink", _LINK_COLUMNS, rows)
