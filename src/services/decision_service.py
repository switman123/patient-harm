"""Human decisions on stored reviews: record them, and list what still needs a person.

Why a separate service from the results store: reviews are written by the engine during a run,
decisions by people afterwards, and the two have different rules. A decision is checked against
the rubric (checks/decision_check.py) and the stored review before it is written, and is never
updated or deleted: a correction is a new decision that supersedes the earlier one. Each decision
carries the hashes of the review and item it was made on, the decision rules (rubric sha256) in
force, and who recorded it as the operating system and the database see them, not only the name
the person typed, plus where it was recorded from (the CLI, or the web UI with the client address
and browser). Tables: references/sql/results_tables.sql (`db-setup`).

The web UI (src/api/) reads through review_detail and interaction_detail, so a person deciding in
the browser sees the same stored record, and every model call behind it, that an audit would.
"""

import hashlib
import json
import logging
import os
import socket
import uuid
from datetime import datetime, timezone

from checks import decision_check
from schemas.decision_schema import HumanDecision, ReviewContext
from services import results_store_service, rubric_service, sqlserver_service
from utils.llm_errors import LLMConfigError

logger = logging.getLogger(__name__)

APP = "patient-harm decisions"
ROUTE_ORDER = ["urgent_physician", "standard_sme", "content_specialist", "logged_with_sampled_audit"]


class DecisionRejected(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


class ReviewNotFound(Exception):
    pass


class InteractionNotFound(Exception):
    pass


VIAS = ("cli", "web")


def connect():
    try:
        return sqlserver_service.connect_with_retry(APP)
    except sqlserver_service.DatabaseConfigError as exc:
        raise results_store_service.ResultsStoreConfigError(str(exc)) from exc


def _os_user() -> str | None:
    try:
        return os.getlogin()
    except OSError:
        return None


def _rubric_sha256() -> str | None:
    try:
        return hashlib.sha256(json.dumps(rubric_service.load_rubric(), sort_keys=True,
                                         ensure_ascii=False).encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001 - recorded as unknown, never blocks a person's decision
        return None


def _git_commit() -> str | None:
    from utils import telemetry

    return telemetry._git_commit() or None


def review_context(conn, s: str, item_review_id: str) -> ReviewContext:
    cur = conn.cursor()
    row = cur.execute("SELECT ItemReviewId, RunId, ItemId, ItemVersion, Route, Risk, ReviewSha256, ItemSha256 "
                      "FROM [%s].[ItemReview] WHERE ItemReviewId = ?" % s, item_review_id).fetchone()
    if row is None:
        raise ReviewNotFound("no stored review %s" % item_review_id)
    claims = [r[0] for r in cur.execute("SELECT ClaimId FROM [%s].[ReviewClaim] WHERE ItemReviewId = ?" % s,
                                        item_review_id).fetchall()]
    findings = [int(r[0]) for r in cur.execute("SELECT FindingId FROM [%s].[ItemFinding] WHERE ItemReviewId = ?" % s,
                                               item_review_id).fetchall()]
    decisions = [str(r[0]) for r in cur.execute("SELECT DecisionId FROM [%s].[ReviewDecision] WHERE ItemReviewId = ?"
                                                % s, item_review_id).fetchall()]
    return ReviewContext(item_review_id=str(row[0]), run_id=str(row[1]), item_id=row[2], item_version=row[3],
                         route=row[4], risk=row[5], review_sha256=row[6], item_sha256=row[7], claim_ids=claims,
                         finding_ids=findings, decision_ids=decisions)


def decision_insert(s: str, decision_id: str, d: HumanDecision, ctx: ReviewContext, decided_at: datetime,
                    via: str = "cli", client_address: str | None = None,
                    client_agent: str | None = None) -> tuple[str, tuple]:
    return ("INSERT INTO [%s].[ReviewDecision] (DecisionId, ItemReviewId, ItemId, ItemVersion, ClaimId, FindingId, "
            "Verdict, Action, Severity, Rationale, EvidenceJson, DecidedBy, DecidedByRole, EngineRoute, EngineRisk, "
            "ReviewSha256, ItemSha256, SupersedesDecisionId, RubricSha256, DecidedAtUtc, RecordedByOsUser, "
            "RecordedByHost, GitCommit, RecordedVia, ClientAddress, ClientUserAgent) VALUES (%s)"
            % (s, ", ".join("?" * 26)),
            (decision_id, ctx.item_review_id, ctx.item_id, ctx.item_version, d.claim_id, d.finding_id, d.verdict,
             d.action, d.severity, d.rationale, json.dumps(d.evidence, ensure_ascii=False) if d.evidence else None,
             d.decided_by, d.role, ctx.route, ctx.risk, ctx.review_sha256, ctx.item_sha256, d.supersedes,
             _rubric_sha256(), decided_at.astimezone(timezone.utc).replace(tzinfo=None), _os_user(),
             socket.gethostname(), _git_commit(), via, (client_address or None) and client_address[:64],
             (client_agent or None) and client_agent[:400]))


def record_decision(d: HumanDecision, conn=None, via: str = "cli", client_address: str | None = None,
                    client_agent: str | None = None, seen_review_sha256: str | None = None) -> str:
    """Check and write one decision; returns its DecisionId. Raises DecisionRejected or ReviewNotFound.

    seen_review_sha256 is the hash of the review the page showed (web UI): a decision is refused if it
    does not match the stored review, so it can only be recorded against exactly what the person saw."""
    if via not in VIAS:
        raise ValueError("via must be one of %s" % ", ".join(VIAS))
    s = results_store_service.schema()
    own = conn is None
    conn = conn or connect()
    try:
        ctx = review_context(conn, s, d.item_review_id)
        problems = decision_check.problems(d, ctx)
        if seen_review_sha256 is not None and seen_review_sha256.strip().lower() != ctx.review_sha256.lower():
            problems.append("the review shown was not the stored review %s; reload it and decide again"
                            % ctx.item_review_id)
        if problems:
            raise DecisionRejected(problems)
        decision_id = str(uuid.uuid4())
        sql, params = decision_insert(s, decision_id, d, ctx, datetime.now(timezone.utc), via, client_address,
                                      client_agent)
        conn.cursor().execute(sql, params)
        conn.commit()
        logger.info("decision %s recorded on review %s (%s v%d) via %s: %s / %s by %s (%s)", decision_id,
                    ctx.item_review_id, ctx.item_id, ctx.item_version, via, d.verdict, d.action, d.decided_by,
                    d.role)
        return decision_id
    finally:
        if own:
            conn.close()


def queue_sql(s: str, include_decided: bool, route: str | None) -> tuple[str, tuple]:
    """The latest review of each item version, with its latest whole-review decision if any.

    Older reviews of the same item version are left out (a re-review replaces them in the queue,
    and both stay stored). Ordered most urgent first, then highest risk, then oldest."""
    where, params = [], []
    if route:
        where.append("r.Route = ?")
        params.append(route)
    if not include_decided:
        where.append("d.DecisionId IS NULL")
    order = " ".join("WHEN '%s' THEN %d" % (name, i) for i, name in enumerate(ROUTE_ORDER))
    sql = ("WITH latest AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY ItemId, ItemVersion ORDER BY ReviewedAtUtc DESC) "
           "AS rn FROM [{s}].[ItemReview]), "
           "decided AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY ItemReviewId ORDER BY DecidedAtUtc DESC) AS rn "
           "FROM [{s}].[ReviewDecision] WHERE ClaimId IS NULL AND FindingId IS NULL) "
           "SELECT r.ItemReviewId, r.ItemId, r.ItemVersion, r.Route, r.Risk, r.ReviewedAtUtc, r.ClaimCount, "
           "r.FailedStepCount, d.DecisionId, d.Verdict, d.Action, d.DecidedBy, d.DecidedAtUtc "
           "FROM latest r LEFT JOIN decided d ON d.ItemReviewId = r.ItemReviewId AND d.rn = 1 "
           "WHERE r.rn = 1{w} ORDER BY CASE r.Route {o} ELSE 99 END, r.Risk DESC, r.ReviewedAtUtc"
           ).format(s=s, w="".join(" AND " + c for c in where), o=order)
    return sql, tuple(params)


def queue(include_decided: bool = False, route: str | None = None, conn=None) -> list[dict]:
    s = results_store_service.schema()
    own = conn is None
    conn = conn or connect()
    try:
        sql, params = queue_sql(s, include_decided, route)
        cur = conn.cursor()
        rows = cur.execute(sql, params).fetchall()
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        if own:
            conn.close()


def _rows(cur, sql: str, *params) -> list[dict]:
    cur.execute(sql, *params)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def review_detail(item_review_id: str, conn=None, with_interactions: bool = False) -> dict:
    """A stored review as a person needs it to decide: the item as reviewed, the review, its claims
    with the judge's evidence, findings, decisions, the run's provenance, whether a newer review of
    the same item version exists, and (with_interactions) every AI interaction behind it."""
    s = results_store_service.schema()
    own = conn is None
    conn = conn or connect()
    try:
        cur = conn.cursor()
        head = _rows(cur, "SELECT ItemReviewId, RunId, ItemId, ItemVersion, ItemSha256, ItemJson, Route, Risk, "
                          "ReasonsJson, LibraryVersion, ClaimSetStatus, ClaimCount, JudgedCount, UncheckedCount, "
                          "FailedStepCount, HarmfulDistractorCount, ReviewJson, ReviewSha256, ReviewedAtUtc "
                          "FROM [%s].[ItemReview] WHERE ItemReviewId = ?" % s, item_review_id)
        if not head:
            raise ReviewNotFound("no stored review %s" % item_review_id)
        review = head[0]
        detail = {
            "review": review,
            "claims": _rows(cur, "SELECT ClaimId, Part, OptionLetter, Role, Kind, Topic, Proposition, Quote, Judged, "
                                 "UncheckedReason, JudgementOutcome, EvidenceStatus, ItemStatus, Severity, Route, "
                                 "ReasonsJson, HighRiskSignalsJson, ReviewerSeveritiesJson, ReviewerGap, "
                                 "ReviewersAgree, JudgeExplanation, CitationsJson, CurrencyFlagsJson, "
                                 "JudgeProblemsJson, ToolCallsJson FROM [%s].[ReviewClaim] WHERE ItemReviewId = ? "
                                 "ORDER BY ClaimId" % s, item_review_id),
            "findings": _rows(cur, "SELECT FindingId, FindingType, Source, Outcome, Part, OptionLetter, Severity, "
                                   "Summary, DetailJson FROM [%s].[ItemFinding] WHERE ItemReviewId = ? "
                                   "ORDER BY FindingId" % s, item_review_id),
            "decisions": _rows(cur, "SELECT DecisionId, ClaimId, FindingId, Verdict, Action, Severity, DecidedBy, "
                                    "DecidedByRole, DecidedAtUtc, SupersedesDecisionId, Rationale, EvidenceJson, "
                                    "ReviewSha256, RecordedByOsUser, RecordedByHost, RecordedByDbLogin, RecordedVia, "
                                    "ClientAddress FROM [%s].[ReviewDecision] WHERE ItemReviewId = ? "
                                    "ORDER BY DecidedAtUtc" % s, item_review_id),
            "run": next(iter(_rows(cur, "SELECT RunId, Command, Arguments, StartedAtUtc, EndedAtUtc, Status, "
                                        "HostName, GitCommit, EnvironmentName, LibraryVersion, LibraryAsOf, "
                                        "RubricSha256 FROM [%s].[ReviewRun] WHERE RunId = ?" % s,
                                   review["RunId"])), None),
            "newer": _rows(cur, "SELECT ItemReviewId, ReviewedAtUtc, Route, Risk FROM [%s].[ItemReview] "
                                "WHERE ItemId = ? AND ItemVersion = ? AND ReviewedAtUtc > ? "
                                "ORDER BY ReviewedAtUtc DESC" % s,
                           review["ItemId"], review["ItemVersion"], review["ReviewedAtUtc"]),
            "interactions": None,
        }
        if with_interactions:
            detail["interactions"] = run_interactions(cur, review["RunId"], review["ItemId"], review["ItemVersion"])
        return detail
    finally:
        if own:
            conn.close()


def _telemetry_schema() -> str:
    from services import telemetry_sql_service

    return telemetry_sql_service.schema()


def run_interactions(cur, run_id, item_id: str, item_version: int) -> list[dict] | None:
    """The AI interactions of one run for one item version (metadata only), or None when the telemetry
    tables cannot be read (telemetry is a separate sink and may be switched off)."""
    import pyodbc

    try:
        t = _telemetry_schema()
        return _rows(cur, "SELECT InteractionId, Kind, Agent, Provider, ServedModel, ClaimId, LoopId, Turn, "
                          "StartedAtUtc, LatencyMs, InputTokens, OutputTokens, CostUsd, StopReason, Status, ErrorType "
                          "FROM [%s].[AiInteraction] WHERE RunId = ? AND ItemId = ? AND ItemVersion = ? "
                          "ORDER BY StartedAtUtc" % t, run_id, item_id, item_version)
    except (pyodbc.Error, LLMConfigError) as exc:
        logger.warning("AI interactions for run %s not available: %s", run_id, type(exc).__name__)
        return None


def interaction_detail(interaction_id: str, conn=None) -> dict:
    """One AI interaction in full: what was sent, what came back, and every tool call."""
    t = _telemetry_schema()
    own = conn is None
    conn = conn or connect()
    try:
        cur = conn.cursor()
        head = _rows(cur, "SELECT * FROM [%s].[AiInteraction] WHERE InteractionId = ?" % t, interaction_id)
        if not head:
            raise InteractionNotFound("no AI interaction %s" % interaction_id)
        tools = _rows(cur, "SELECT Sequence, ToolUseId, ToolName, IsError, StartedAtUtc, LatencyMs, InputJson, "
                           "OutputJson FROM [%s].[AiToolCall] WHERE InteractionId = ? ORDER BY Sequence" % t,
                      interaction_id)
        return {"interaction": head[0], "tool_calls": tools}
    finally:
        if own:
            conn.close()
