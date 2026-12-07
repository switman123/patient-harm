"""Human decisions: people decide, the engine records it, and only by the rubric's rules."""

import pytest
from pydantic import ValidationError

from checks import decision_check
from schemas.decision_schema import HumanDecision, ReviewContext
from services import decision_service, results_store_service, sqlserver_service

REVIEW = "11111111-1111-1111-1111-111111111111"
EARLIER = "22222222-2222-2222-2222-222222222222"


def ctx(route="urgent_physician", **kw):
    base = dict(item_review_id=REVIEW, run_id="run-1", item_id="ITEM-002", item_version=1, route=route, risk=4,
                review_sha256="r" * 64, item_sha256="i" * 64, claim_ids=["ITEM-002-v1-C05"], finding_ids=[7, 8],
                decision_ids=[EARLIER])
    return ReviewContext(**{**base, **kw})


def decision(**kw):
    base = dict(item_review_id=REVIEW, verdict="agree", action="revise_item", rationale="tenfold overdose in the key",
                decided_by="Dr Test", role="physician")
    return HumanDecision(**{**base, **kw})


# --- rules -----------------------------------------------------------------------------------------

def test_a_physician_agreeing_on_an_urgent_review_is_accepted():
    assert decision_check.problems(decision(), ctx()) == []


def test_an_urgent_review_needs_a_physician():
    out = decision_check.problems(decision(role="sme"), ctx())
    assert len(out) == 1 and "needs a decision by: physician" in out[0]
    assert decision_check.problems(decision(role="sme"), ctx(route="standard_sme")) == []


def test_a_route_the_rubric_does_not_list_needs_the_most_senior_role():
    assert decision_check.problems(decision(role="sme"), ctx(route="something_new"))
    assert decision_check.problems(decision(), ctx(route="something_new")) == []


def test_vocabularies_come_from_the_rubric():
    out = decision_check.problems(decision(verdict="looks fine", action="approve", role="intern"), ctx())
    assert any("verdict" in p for p in out) and any("action" in p for p in out) and any("role" in p for p in out)


def test_unable_to_decide_can_only_escalate_or_ask_for_more():
    assert decision_check.problems(decision(verdict="unable_to_decide", action="keep_item"), ctx())
    assert decision_check.problems(decision(verdict="unable_to_decide", action="escalate"), ctx()) == []


def test_a_decision_can_only_point_inside_its_own_review():
    assert decision_check.problems(decision(claim_id="ITEM-002-v1-C05"), ctx()) == []
    assert decision_check.problems(decision(finding_id=8), ctx()) == []
    assert decision_check.problems(decision(supersedes=EARLIER.upper()), ctx()) == []
    assert "not part of review" in decision_check.problems(decision(claim_id="ITEM-009-v1-C01"), ctx())[0]
    assert "not part of review" in decision_check.problems(decision(finding_id=99), ctx())[0]
    assert "supersede" in decision_check.problems(decision(supersedes="33333333-3333-3333-3333-333333333333"),
                                                  ctx())[0]
    assert decision_check.problems(decision(claim_id="ITEM-002-v1-C05", finding_id=8), ctx())


def test_a_rationale_and_a_name_are_required():
    with pytest.raises(ValidationError):
        decision(rationale="   ")
    with pytest.raises(ValidationError):
        decision(decided_by="")
    with pytest.raises(ValidationError):
        decision(severity=5)


# --- recording -------------------------------------------------------------------------------------

class FakeCursor:
    def __init__(self, conn):
        self.conn, self._rows, self.description = conn, [], []

    def execute(self, sql, *params):
        self.conn.executed.append((sql, params))
        if sql.startswith("SELECT ItemReviewId"):
            self._rows = [self.conn.review] if self.conn.review else []
        elif "FROM [PH].[ReviewClaim]" in sql:
            self._rows = [("ITEM-002-v1-C05",)]
        elif "FROM [PH].[ItemFinding]" in sql:
            self._rows = [(7,), (8,)]
        elif "FROM [PH].[ReviewDecision]" in sql:
            self._rows = [(EARLIER,)]
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, review=(REVIEW, "run-1", "ITEM-002", 1, "urgent_physician", 4, "r" * 64, "i" * 64)):
        self.review, self.executed, self.commits = review, [], 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def close(self):
        pass


@pytest.fixture
def ph(set_config):
    set_config({"ResultsStore": {"Schema": "PH"}})


def inserts(conn):
    return [(sql, p) for sql, p in conn.executed if sql.startswith("INSERT")]


def test_a_decision_is_written_with_what_the_person_saw(ph):
    conn = FakeConn()
    decision_id = decision_service.record_decision(decision(severity=4, evidence=["DOC-1"], supersedes=EARLIER),
                                                   conn=conn)
    [(sql, (params,))] = inserts(conn)
    cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    row = dict(zip(cols, params))
    assert row["DecisionId"] == decision_id and row["ItemReviewId"] == REVIEW and conn.commits == 1
    assert (row["EngineRoute"], row["EngineRisk"]) == ("urgent_physician", 4)
    assert row["ReviewSha256"] == "r" * 64 and row["ItemSha256"] == "i" * 64
    assert row["SupersedesDecisionId"] == EARLIER and row["EvidenceJson"] == '["DOC-1"]'
    assert len(row["RubricSha256"]) == 64 and row["RecordedByHost"]


def test_a_refused_decision_is_not_written(ph):
    conn = FakeConn()
    with pytest.raises(decision_service.DecisionRejected) as err:
        decision_service.record_decision(decision(role="content_specialist", action="approve"), conn=conn)
    assert len(err.value.problems) == 2 and not inserts(conn) and conn.commits == 0


def test_a_decision_on_a_review_that_is_not_stored_is_refused(ph):
    with pytest.raises(decision_service.ReviewNotFound):
        decision_service.record_decision(decision(), conn=FakeConn(review=None))


def test_the_queue_shows_the_latest_review_per_item_version_most_urgent_first():
    sql, params = decision_service.queue_sql("PH", include_decided=False, route="urgent_physician")
    assert "PARTITION BY ItemId, ItemVersion ORDER BY ReviewedAtUtc DESC" in sql
    assert "d.DecisionId IS NULL" in sql and "ClaimId IS NULL AND FindingId IS NULL" in sql
    assert sql.index("'urgent_physician' THEN 0") < sql.index("'logged_with_sampled_audit' THEN 3")
    assert params == ("urgent_physician",)
    sql, params = decision_service.queue_sql("PH", include_decided=True, route=None)
    assert "d.DecisionId IS NULL" not in sql and params == ()


def test_the_decision_table_is_in_the_results_ddl():
    batches = sqlserver_service.ddl_batches(results_store_service.DDL_FILE, "PH")
    table = next(b for b in batches if "CREATE TABLE [PH].[ReviewDecision]" in b)
    assert "SupersedesDecisionId" in table and "DEFAULT SUSER_SNAME()" in table and "Rationale" in table


def test_a_dropped_login_is_retried_but_bad_settings_are_not(monkeypatch):
    calls = []

    def flaky(app):
        calls.append(app)
        if len(calls) < 2:
            raise ConnectionError("login timeout")
        return "conn"

    monkeypatch.setattr(sqlserver_service, "connect", flaky)
    assert sqlserver_service.connect_with_retry("x", attempts=3, backoff=0) == "conn" and len(calls) == 2

    def misconfigured(app):
        calls.append(app)
        raise sqlserver_service.DatabaseConfigError("DatabaseServer is missing")

    calls.clear()
    monkeypatch.setattr(sqlserver_service, "connect", misconfigured)
    with pytest.raises(sqlserver_service.DatabaseConfigError):
        sqlserver_service.connect_with_retry("x", attempts=3, backoff=0)
    assert len(calls) == 1


def test_where_a_decision_was_recorded_from_is_kept(ph):
    conn = FakeConn()
    decision_service.record_decision(decision(), conn=conn, via="web", client_address="127.0.0.1",
                                     client_agent="Edge", seen_review_sha256="R" * 64)
    [(sql, (params,))] = inserts(conn)
    cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    row = dict(zip(cols, params))
    assert len(cols) == len(params) == 26
    assert (row["RecordedVia"], row["ClientAddress"], row["ClientUserAgent"]) == ("web", "127.0.0.1", "Edge")
    conn = FakeConn()
    decision_service.record_decision(decision(), conn=conn)
    [(sql, (params,))] = inserts(conn)
    assert dict(zip(cols, params))["RecordedVia"] == "cli"


def test_a_decision_on_a_review_other_than_the_one_shown_is_refused(ph):
    conn = FakeConn()
    with pytest.raises(decision_service.DecisionRejected) as err:
        decision_service.record_decision(decision(), conn=conn, via="web", seen_review_sha256="x" * 64)
    assert "reload" in err.value.problems[0] and not inserts(conn)


def test_existing_decision_tables_get_the_new_columns():
    batches = sqlserver_service.ddl_batches(results_store_service.DDL_FILE, "PH")
    for column in ("RecordedVia", "ClientAddress", "ClientUserAgent"):
        assert any("COL_LENGTH(N'[PH].[ReviewDecision]', N'%s') IS NULL" % column in b and "ALTER TABLE" in b
                   for b in batches)
