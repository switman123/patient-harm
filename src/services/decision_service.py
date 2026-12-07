"""Human decisions on stored reviews: record them, and list what still needs a person.

Why a separate service from the results store: reviews are written by the engine during a run,
decisions by people afterwards, and the two have different rules. A decision is checked against
the rubric (checks/decision_check.py) and the stored review before it is written, and is never
updated or deleted: a correction is a new decision that supersedes the earlier one. Each decision
carries the hashes of the review and item it was made on, the decision rules (rubric sha256) in
force, and who recorded it as the operating system and the database see them, not only the name
the person typed. Tables: references/sql/results_tables.sql (`db-setup`).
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

logger = logging.getLogger(__name__)

APP = "patient-harm decisions"
ROUTE_ORDER = ["urgent_physician", "standard_sme", "content_specialist", "logged_with_sampled_audit"]


class DecisionRejected(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


class ReviewNotFound(Exception):
    pass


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


def decision_insert(s: str, decision_id: str, d: HumanDecision, ctx: ReviewContext,
                    decided_at: datetime) -> tuple[str, tuple]:
    return ("INSERT INTO [%s].[ReviewDecision] (DecisionId, ItemReviewId, ItemId, ItemVersion, ClaimId, FindingId, "
            "Verdict, Action, Severity, Rationale, EvidenceJson, DecidedBy, DecidedByRole, EngineRoute, EngineRisk, "
            "ReviewSha256, ItemSha256, SupersedesDecisionId, RubricSha256, DecidedAtUtc, RecordedByOsUser, "
            "RecordedByHost, GitCommit) VALUES (%s)" % (s, ", ".join("?" * 23)),
            (decision_id, ctx.item_review_id, ctx.item_id, ctx.item_version, d.claim_id, d.finding_id, d.verdict,
             d.action, d.severity, d.rationale, json.dumps(d.evidence, ensure_ascii=False) if d.evidence else None,
             d.decided_by, d.role, ctx.route, ctx.risk, ctx.review_sha256, ctx.item_sha256, d.supersedes,
             _rubric_sha256(), decided_at.astimezone(timezone.utc).replace(tzinfo=None), _os_user(),
             socket.gethostname(), _git_commit()))


def record_decision(d: HumanDecision, conn=None) -> str:
    """Check and write one decision; returns its DecisionId. Raises DecisionRejected or ReviewNotFound."""
    s = results_store_service.schema()
    own = conn is None
    conn = conn or connect()
    try:
        ctx = review_context(conn, s, d.item_review_id)
        problems = decision_check.problems(d, ctx)
        if problems:
            raise DecisionRejected(problems)
        decision_id = str(uuid.uuid4())
        sql, params = decision_insert(s, decision_id, d, ctx, datetime.now(timezone.utc))
        conn.cursor().execute(sql, params)
        conn.commit()
        logger.info("decision %s recorded on review %s (%s v%d): %s / %s by %s (%s)", decision_id,
                    ctx.item_review_id, ctx.item_id, ctx.item_version, d.verdict, d.action, d.decided_by, d.role)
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


def review_detail(item_review_id: str, conn=None) -> dict:
    """A stored review as a person needs it to decide: the review, its claims, findings and decisions."""
    s = results_store_service.schema()
    own = conn is None
    conn = conn or connect()
    try:
        cur = conn.cursor()

        def rows(sql):
            cur.execute(sql % s, item_review_id)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

        head = rows("SELECT ItemReviewId, RunId, ItemId, ItemVersion, Route, Risk, ReasonsJson, LibraryVersion, "
                    "ClaimCount, JudgedCount, UncheckedCount, FailedStepCount, HarmfulDistractorCount, ReviewedAtUtc "
                    "FROM [%s].[ItemReview] WHERE ItemReviewId = ?")
        if not head:
            raise ReviewNotFound("no stored review %s" % item_review_id)
        return {
            "review": head[0],
            "claims": rows("SELECT ClaimId, Part, OptionLetter, Topic, Judged, EvidenceStatus, ItemStatus, Severity, "
                           "Route, UncheckedReason, ReasonsJson FROM [%s].[ReviewClaim] WHERE ItemReviewId = ? "
                           "ORDER BY ClaimId"),
            "findings": rows("SELECT FindingId, FindingType, Source, Outcome, Part, OptionLetter, Severity, Summary "
                             "FROM [%s].[ItemFinding] WHERE ItemReviewId = ? ORDER BY FindingId"),
            "decisions": rows("SELECT DecisionId, ClaimId, FindingId, Verdict, Action, Severity, DecidedBy, "
                              "DecidedByRole, DecidedAtUtc, SupersedesDecisionId, Rationale "
                              "FROM [%s].[ReviewDecision] WHERE ItemReviewId = ? ORDER BY DecidedAtUtc"),
        }
    finally:
        if own:
            conn.close()
