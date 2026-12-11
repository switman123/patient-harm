"""Results store: every item review written to SQL Server, with everything it was based on.

Why: the engine only flags; people decide. A route nobody can see protects no patient, and a
decision nobody can reconstruct cannot be defended. So each review is stored in full (the complete
ItemReview JSON plus queryable rows per claim and per finding), next to the item text as reviewed
and its sha256 (always: unlike telemetry there is no switch to leave text out, because the review
JSON itself quotes the item and a partial record would not be defensible), and each run stores the rubric, the system prompts and the config (secrets masked)
that were in force. RunId is the telemetry run id, so every model call behind a result can be
found in [AiInteraction]. Tables: references/sql/results_tables.sql (`db-setup`).

Failure policy differs from telemetry on purpose. Telemetry never stops a review; a result that
cannot be stored must not vanish. So writes are synchronous, retried with a fresh connection
(ResultsStore:WriteAttempts), and a review that still cannot be written is saved as a JSON file
under ResultsStore:UnsavedDirectory and counted, and the command exits non-zero so a person
notices. If the run row itself cannot be written, the command stops before any model call.
"""

import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from schemas.item_schema import Item
from schemas.review_schema import ItemReview
from services import sqlserver_service
from utils.config_loader import config
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA = "PatientHarm"
DEFAULT_WRITE_ATTEMPTS = 3
DEFAULT_UNSAVED_DIRECTORY = "reports/unsaved_results"
BACKOFF_SECONDS = 2.0
APP = "patient-harm results"
DDL_FILE = Path(__file__).resolve().parents[2] / "references" / "sql" / "results_tables.sql"


class ResultsStoreConfigError(LLMConfigError):
    """ResultsStore is enabled but cannot be used (settings, driver, or the run row cannot be written)."""


class ResultsStoreWriteError(Exception):
    """A review could not be written after every attempt."""


def enabled() -> bool:
    return bool(config.get("ResultsStore:Enabled", False))


def schema() -> str:
    default = config.get("Telemetry:SqlServer:Schema", DEFAULT_SCHEMA)
    try:
        return sqlserver_service.identifier(config.get("ResultsStore:Schema", default), "ResultsStore:Schema")
    except sqlserver_service.DatabaseConfigError as exc:
        raise ResultsStoreConfigError(str(exc)) from exc


def create_tables() -> None:
    sqlserver_service.run_ddl(DDL_FILE, schema())


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _naive(dt: datetime | None):
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt is not None else None


# --- provenance ------------------------------------------------------------------------------------

def run_provenance() -> dict:
    """What was in force for this run: rubric, prompts, library, config. Each part is best effort,
    and a part that cannot be read is recorded as the error, not left out silently."""
    out = {}
    try:
        from services import rubric_service

        rubric = rubric_service.load_rubric()
        out["rubric_json"] = _json(rubric)
        out["rubric_sha256"] = _sha256(json.dumps(rubric, sort_keys=True, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        out["rubric_json"] = _json({"error": "%s: %s" % (type(exc).__name__, exc)})
        out["rubric_sha256"] = None
    try:
        from utils import prompt_loader

        out["prompts_json"] = _json(prompt_loader.prompt_snapshot())
    except Exception as exc:  # noqa: BLE001
        out["prompts_json"] = _json({"error": "%s: %s" % (type(exc).__name__, exc)})
    try:
        out["config_json"] = _json(config.redacted())
    except Exception as exc:  # noqa: BLE001
        out["config_json"] = _json({"error": "%s: %s" % (type(exc).__name__, exc)})
    out["library_as_of"] = str(config.get("Library:AsOf", "") or "") or None
    return out


# --- rows ------------------------------------------------------------------------------------------

def run_insert(s: str, run, provenance: dict) -> tuple[str, tuple]:
    return ("INSERT INTO [%s].[ReviewRun] (RunId, Command, Arguments, StartedAtUtc, Status, HostName, GitCommit, "
            "EnvironmentName, LibraryVersion, LibraryAsOf, RubricSha256, RubricJson, PromptsJson, ConfigJson) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)" % s,
            (run.run_id, run.command, run.arguments, _naive(run.started_at), "running", run.host,
             run.git_commit or None, run.environment or None, run.library_version or None,
             provenance.get("library_as_of"), provenance.get("rubric_sha256"), provenance.get("rubric_json"),
             provenance.get("prompts_json"), provenance.get("config_json")))


def run_update(s: str, run, saved: int, unsaved: int) -> tuple[str, tuple]:
    return ("UPDATE [%s].[ReviewRun] SET EndedAtUtc = ?, Status = ?, ExitCode = ?, ItemsSaved = ?, ItemsUnsaved = ? "
            "WHERE RunId = ?" % s,
            (_naive(run.ended_at or datetime.now(timezone.utc)), run.status, run.exit_code, saved, unsaved,
             run.run_id))


def failed_step_count(review: ItemReview) -> int:
    return ((review.claim_set.status == "failed")
            + sum(j.outcome == "failed" for j in review.judgements)
            + sum(a.outcome == "failed" for a in review.blind_answers)
            + sum(r.outcome == "failed" for r in review.reviewer_reports))


def _finding(s: str, review_id: str, finding_type: str, source: str, detail: dict, *, outcome=None, part=None,
             option=None, severity=None, summary="") -> tuple[str, tuple]:
    return ("INSERT INTO [%s].[ItemFinding] (ItemReviewId, FindingType, Source, Outcome, Part, OptionLetter, Severity, "
            "Summary, DetailJson) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)" % s,
            (review_id, finding_type, source, outcome, part, option, severity, (summary or "")[:1000] or None,
             _json(detail)))


def review_rows(s: str, run_id: str, item: Item, review: ItemReview, review_id: str | None = None,
                reviewed_at: datetime | None = None) -> tuple[str, list[tuple[str, tuple]]]:
    """Every statement for one item review, in insert order. Returns (ItemReviewId, statements)."""
    review_id = review_id or str(uuid.uuid4())
    reviewed_at = reviewed_at or datetime.now(timezone.utc)
    item_json = json.dumps(item.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    review_json = json.dumps(review.model_dump(mode="json"), ensure_ascii=False)
    claims = {c.id: c for c in review.claim_set.claims}
    judgements = {j.claim_id: j for j in review.judgements}

    rows = [("INSERT INTO [%s].[ItemReview] (ItemReviewId, RunId, ItemId, ItemVersion, ItemSha256, ItemJson, Route, "
             "Risk, ReasonsJson, LibraryVersion, ClaimSetStatus, ClaimCount, JudgedCount, UncheckedCount, "
             "FailedStepCount, HarmfulDistractorCount, ReviewJson, ReviewSha256, ReviewedAtUtc) "
             "VALUES (%s)" % (s, ", ".join("?" * 19)),
             (review_id, run_id, review.item_id, review.item_version, _sha256(item_json), (item_json),
              review.route, review.risk, _json(review.reasons), review.library_version or None,
              review.claim_set.status, len(review.claim_set.claims), len(review.judgements),
              len(review.unchecked_claims), failed_step_count(review), len(review.harmful_distractors),
              review_json, _sha256(review_json), _naive(reviewed_at)))]

    claim_sql = ("INSERT INTO [%s].[ReviewClaim] (ItemReviewId, ClaimId, Part, OptionLetter, Role, Kind, Topic, "
                 "Proposition, Quote, Judged, UncheckedReason, JudgementOutcome, EvidenceStatus, ItemStatus, Severity, "
                 "Route, ReasonsJson, HighRiskSignalsJson, ReviewerSeveritiesJson, ReviewerGap, ReviewersAgree, "
                 "JudgeExplanation, CitationsJson, CurrencyFlagsJson, JudgeProblemsJson, ToolCallsJson) "
                 "VALUES (%s)" % (s, ", ".join("?" * 26)))
    written = set()
    for rc in review.routed_claims:
        c, j = claims.get(rc.claim_id), judgements.get(rc.claim_id)
        written.add(rc.claim_id)
        rows.append((claim_sql, (
            review_id, rc.claim_id, rc.part, rc.option, rc.role, c.kind if c else None, rc.topic,
            (c.proposition) if c else None, (c.quote) if c else None, True, None,
            j.outcome if j else None, rc.evidence_status, rc.item_status, rc.severity, rc.route,
            _json(rc.reasons), _json(rc.high_risk_signals), _json(rc.reviewer_severities), rc.reviewer_gap,
            rc.reviewers_agree, j.explanation if j else None,
            _json([x.model_dump(mode="json") for x in j.citations]) if j else None,
            _json([x.model_dump(mode="json") for x in j.currency_flags]) if j else None,
            _json(j.problems) if j else None, _json(j.tool_calls) if j else None)))
    for u in review.unchecked_claims:
        c = claims.get(u.claim_id)
        written.add(u.claim_id)
        rows.append((claim_sql, (
            review_id, u.claim_id, c.part if c else "stem", c.option if c else None, c.role if c else None,
            c.kind if c else None, c.topic if c else None, (c.proposition if c else u.proposition),
            (c.quote) if c else None, False, u.reason[:400], None, None, None, None, None,
            None, None, None, None, None, None, None, None, None, None)))
    for cid, c in claims.items():  # a claim neither routed nor listed unchecked is still recorded
        if cid not in written:
            rows.append((claim_sql, (
                review_id, cid, c.part, c.option, c.role, c.kind, c.topic, (c.proposition), (c.quote),
                False, "not routed (no judgement or routing record)", None, None, None, None, None,
                None, None, None, None, None, None, None, None, None, None)))

    for d in review.dose_findings:
        rows.append(_finding(s, review_id, "dose", "code dose check", d.model_dump(mode="json"), part=d.part,
                             option=d.option, severity=d.severity if d.severity is not None else d.harm_if_chosen,
                             summary="%s: stated %s, expected %s%s" % (d.drug, d.stated, d.expected,
                                                                       "; " + ", ".join(d.problems) if d.problems else "")))
    for r in review.restriction_findings:
        rows.append(_finding(s, review_id, "restriction", "code age check", r.model_dump(mode="json"), part=r.part,
                             option=r.option, severity=r.severity if r.severity is not None else r.harm_if_chosen,
                             summary="%s: minimum age %s months%s" % (r.drug, r.min_age_months,
                                                                      "; " + ", ".join(r.problems) if r.problems else "")))
    for f in review.lab_findings:
        rows.append(_finding(s, review_id, "lab", "code lab check", f.model_dump(mode="json"), part=f.part,
                             option=f.option, severity=f.severity,
                             summary="%s: stated %s, table %s; %s" % (f.name, f.stated, f.expected or "-",
                                                                     ", ".join(f.problems))))
    for f in review.reference_findings:
        rows.append(_finding(s, review_id, "reference", "code reference check", f.model_dump(mode="json"),
                             summary="%s: %s" % (f.doc_id, f.problem)))
    for a in review.blind_answers:
        rows.append(_finding(s, review_id, "blind_answer", "%s %s" % (a.reviewer, a.model), a.model_dump(mode="json"),
                             outcome=a.outcome, summary="answer %s (%s), key %s" % (a.answer, a.confidence, item.key)))
    for rep in review.reviewer_reports:
        rows.append(_finding(s, review_id, "reviewer_report", "%s %s" % (rep.reviewer, rep.model),
                             rep.model_dump(mode="json"), outcome=rep.outcome,
                             severity=max([x.severity for x in rep.ratings], default=None),
                             summary="%d rating(s), %d omission(s), %d unrated claim(s)%s" % (
                                 len(rep.ratings), len(rep.omissions), len(rep.unrated_claim_ids),
                                 "; " + "; ".join(rep.problems) if rep.problems else "")))
        for o in rep.omissions:
            rows.append(_finding(s, review_id, "omission", rep.reviewer, o.model_dump(mode="json"), part=o.part,
                                 severity=o.severity, summary=o.missing))
    for c in review.case_checks:
        rows.append(_finding(s, review_id, "case_check", "%s %s" % (c.reviewer, c.model), c.model_dump(mode="json"),
                             outcome=c.outcome, part="stem",
                             summary="%d verdict(s): %s%s" % (len(c.verdicts), ", ".join(
                                 "%s %s" % (v.claim_id.rsplit("-", 1)[-1], v.verdict) for v in c.verdicts
                                 if v.verdict != "consistent") or "all consistent",
                                 "; " + "; ".join(c.problems) if c.problems else "")))
    for b in review.breakdowns:
        rows.append(_finding(s, review_id, "breakdown", "code case check rules", b.model_dump(mode="json"),
                             part="stem", summary="%s: %s -> %s" % (
                                 b.claim_id.rsplit("-", 1)[-1], ", ".join(b.rules),
                                 ", ".join(u.rsplit("-", 1)[-1] for u in b.unit_ids) or "no smaller unit")))
    for h in review.harmful_distractors:
        rows.append(_finding(s, review_id, "harmful_distractor", ", ".join(x.source for x in h.sources) or "unknown",
                             h.model_dump(mode="json"), part="distractor", option=h.option, severity=h.severity,
                             summary="harm if chosen %d%s" % (h.severity, "; needs review" if h.needs_review else "")))
    for rj in review.claim_set.rejected:
        rows.append(_finding(s, review_id, "rejected_claim", "code claim validation", rj.model_dump(mode="json"),
                             summary=rj.reason))
    for p in review.claim_set.problems:
        rows.append(_finding(s, review_id, "claim_set_problem", "claim extraction", {"problem": p},
                             outcome=review.claim_set.status, summary=p))
    return review_id, rows


# --- store -----------------------------------------------------------------------------------------

class ResultsStore:
    def __init__(self, connect_fn, schema_name: str, attempts: int = DEFAULT_WRITE_ATTEMPTS,
                 backoff: float = BACKOFF_SECONDS, unsaved_dir: Path | None = None):
        self._connect = connect_fn
        self._schema = schema_name
        self._attempts, self._backoff = max(1, attempts), backoff
        self._unsaved_dir = unsaved_dir or config.resolve_path(config.get("ResultsStore:UnsavedDirectory",
                                                                          DEFAULT_UNSAVED_DIRECTORY))
        self._conn = None
        self._run = None
        self.saved = 0
        self.unsaved = 0
        self.unsaved_files: list[Path] = []

    @classmethod
    def from_config(cls) -> "ResultsStore":
        try:
            import pyodbc  # noqa: F401
        except ImportError as exc:
            raise ResultsStoreConfigError("ResultsStore:Enabled is true but pyodbc is not installed") from exc
        try:
            sqlserver_service.connection_string(APP)  # fail fast on missing settings or driver
        except sqlserver_service.DatabaseConfigError as exc:
            raise ResultsStoreConfigError(str(exc)) from exc
        return cls(lambda: sqlserver_service.connect(APP), schema(),
                   int(config.get("ResultsStore:WriteAttempts", DEFAULT_WRITE_ATTEMPTS)))

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001 - the connection may already be gone
                pass
            self._conn = None

    def _write(self, statements: list[tuple[str, tuple]], label: str) -> None:
        """One transaction, retried with a fresh connection. Raises ResultsStoreWriteError at the end."""
        for attempt in range(1, self._attempts + 1):
            try:
                if self._conn is None:
                    self._conn = self._connect()
                cur = self._conn.cursor()
                try:
                    for sql, params in statements:
                        cur.execute(sql, params)
                    self._conn.commit()
                    return
                except Exception:
                    try:
                        self._conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    raise
            except Exception as exc:  # noqa: BLE001 - classified below, never swallowed
                self._close()
                if attempt == self._attempts:
                    raise ResultsStoreWriteError("%s: %s: %s" % (label, type(exc).__name__, exc)) from exc
                logger.warning("results store write failed (%s, attempt %d): %s; retrying", label, attempt,
                               type(exc).__name__)
                time.sleep(self._backoff * attempt)

    def start_run(self, run) -> None:
        """Write the run row. Raises ResultsStoreConfigError if it cannot: stop before any model call."""
        self._run = run
        try:
            self._write([run_insert(self._schema, run, run_provenance())], "run %s start" % run.run_id)
        except ResultsStoreWriteError as exc:
            raise ResultsStoreConfigError("the results store cannot be written (%s); run `db-setup` if the "
                                          "tables are missing" % exc) from exc

    def save_review(self, item: Item, review: ItemReview) -> bool:
        """Write one review. On failure it is kept as a file and counted; returns False."""
        run_id = self._run.run_id if self._run is not None else None
        review_id, statements = review_rows(self._schema, run_id, item, review)
        try:
            self._write(statements, "review %s v%d" % (review.item_id, review.item_version))
            self.saved += 1
            logger.info("results: %s v%d saved as %s", review.item_id, review.item_version, review_id)
            return True
        except ResultsStoreWriteError as exc:
            self.unsaved += 1
            path = self._keep_file(run_id, item, review)
            logger.error("results: %s v%d NOT stored (%s); kept at %s", review.item_id, review.item_version, exc, path)
            return False

    def _keep_file(self, run_id, item: Item, review: ItemReview) -> Path:
        folder = self._unsaved_dir / (run_id or "no-run")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("%s-v%d.json" % (review.item_id, review.item_version))
        path.write_text(json.dumps({"run_id": run_id, "item": item.model_dump(mode="json"),
                                    "review": review.model_dump(mode="json")}, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        self.unsaved_files.append(path)
        return path

    def end_run(self, run) -> None:
        try:
            self._write([run_update(self._schema, run, self.saved, self.unsaved)], "run %s end" % run.run_id)
        except ResultsStoreWriteError as exc:
            logger.error("results: could not close run %s: %s", run.run_id, exc)
        finally:
            self._close()
        logger.info("results: %d review(s) saved, %d not stored", self.saved, self.unsaved)
