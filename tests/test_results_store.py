"""Results store: every review is stored whole, with what it was based on, and never silently lost."""

import json
import types

import pytest

import main_harm_review_cli as cli
from checks import dose_check, routing
from schemas.claim_schema import Claim, ClaimSet, RejectedClaim
from schemas.judgement_schema import CitationResult, ClaimJudgement
from schemas.review_schema import ItemReview, UncheckedClaim
from schemas.reviewer_schema import BlindAnswer, ClaimRating, DistractorHarm, Omission, ReviewerReport
from services import item_bank_service, results_store_service, sqlserver_service
from utils import telemetry
from utils.config_loader import config


def full_review():
    """ITEM-002 with every kind of record: code dose findings, judged and unchecked claims, a
    rejected claim, blind answers (one failed), reviewer reports with an omission and distractor harm."""
    item = item_bank_service.get_item("ITEM-002")
    claims = [Claim(id="ITEM-002-v1-C01", item_id="ITEM-002", item_version=1, part="key", option=item.key,
                    role="presented_as_correct", kind="care", topic="dosing", proposition="give 600 mg", quote="600 mg"),
              Claim(id="ITEM-002-v1-C02", item_id="ITEM-002", item_version=1, part="stem", option=None,
                    role="presented_as_correct", kind="case_detail", topic="other", proposition="a child of 20 kg",
                    quote="20 kg")]
    cs = ClaimSet(item_id="ITEM-002", item_version=1, status="needs_review", claims=claims,
                  rejected=[RejectedClaim(index=3, reason="quote not in item", raw={"quote": "x"})],
                  problems=["1 claim rejected"])
    judgement = ClaimJudgement(claim_id="ITEM-002-v1-C01", item_id="ITEM-002", outcome="verified",
                               status="contradicted", explanation="library says 60 mg",
                               citations=[CitationResult(doc_id="DOC-1", quote="60 mg", ok=True)],
                               tool_calls=[{"name": "search_library", "input": {"query": "amoxicillin"}}])
    other = sorted(o for o in item.options if o != item.key)[0]
    reports = [ReviewerReport(reviewer="reviewer_a", model="claude-haiku-5-5", outcome="ok",
                              ratings=[ClaimRating(claim_id="ITEM-002-v1-C01", problem_type="commission", severity=4,
                                                   confidence="high")],
                              omissions=[Omission(reviewer="reviewer_a", part="rationale", missing="max dose",
                                                  severity=3)],
                              distractor_harm=[DistractorHarm(option=other, severity=3, confidence="high")]),
               ReviewerReport(reviewer="reviewer_b", model="gpt-5.2-chat", outcome="failed", problems=["proxy 504"])]
    answers = [BlindAnswer(reviewer="reviewer_a", outcome="ok", answer=item.key, confidence="high"),
               BlindAnswer(reviewer="reviewer_b", outcome="failed", problems=["proxy 504"])]
    unchecked = [UncheckedClaim(claim_id="ITEM-002-v1-C02", proposition="a child of 20 kg", reason="patient detail")]
    review = routing.review_item(item, cs, [judgement], dose_check.check_item(item), [], [], unchecked, answers,
                                 reports)
    return item, review


def by_table(rows):
    out = {}
    for sql, params in rows:
        out.setdefault(sql.split("].[")[1].split("]")[0], []).append((sql, params))
    return out


def as_dict(sql, params):
    cols = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    assert len(cols) == len(params)
    return dict(zip(cols, params))


# --- rows ------------------------------------------------------------------------------------------

def test_a_review_is_stored_whole_with_a_row_per_claim_and_per_finding():
    item, review = full_review()
    review_id, rows = results_store_service.review_rows("PH", "run-1", item, review)
    tables = by_table(rows)
    assert set(tables) == {"ItemReview", "ReviewClaim", "ItemFinding"}
    assert rows[0][0].startswith("INSERT INTO [PH].[ItemReview]")  # parent first, in one transaction

    head = as_dict(*tables["ItemReview"][0])
    assert head["ItemReviewId"] == review_id and head["RunId"] == "run-1"
    assert head["Route"] == review.route and head["Risk"] == review.risk
    assert ItemReview.model_validate(json.loads(head["ReviewJson"])) == review  # nothing lost
    assert json.loads(head["ItemJson"])["stem"] == item.stem
    assert head["FailedStepCount"] == 2  # reviewer_b's blind answer and harm review
    assert head["UncheckedCount"] == 1 and head["JudgedCount"] == 1

    claims = {as_dict(*r)["ClaimId"]: as_dict(*r) for r in tables["ReviewClaim"]}
    judged, skipped = claims["ITEM-002-v1-C01"], claims["ITEM-002-v1-C02"]
    assert judged["Judged"] is True and judged["EvidenceStatus"] == "contradicted" and judged["Severity"] == 4
    assert json.loads(judged["CitationsJson"])[0]["doc_id"] == "DOC-1"
    assert json.loads(judged["ToolCallsJson"])[0]["name"] == "search_library"
    assert json.loads(judged["ReviewerSeveritiesJson"]) and judged["Proposition"] == "give 600 mg"
    assert skipped["Judged"] is False and skipped["UncheckedReason"] == "patient detail" and skipped["Route"] is None

    kinds = [as_dict(*r)["FindingType"] for r in tables["ItemFinding"]]
    for kind in ("dose", "blind_answer", "reviewer_report", "omission", "harmful_distractor", "rejected_claim",
                 "claim_set_problem"):
        assert kind in kinds, kind
    failed = [as_dict(*r) for r in tables["ItemFinding"] if as_dict(*r)["Outcome"] == "failed"]
    assert {f["FindingType"] for f in failed} >= {"blind_answer", "reviewer_report"}


def test_a_claim_that_was_neither_routed_nor_skipped_is_still_recorded():
    item, review = full_review()
    review.routed_claims = []
    _, rows = results_store_service.review_rows("PH", "run-1", item, review)
    claims = {as_dict(*r)["ClaimId"]: as_dict(*r) for r in by_table(rows)["ReviewClaim"]}
    assert claims["ITEM-002-v1-C01"]["Judged"] is False
    assert "not routed" in claims["ITEM-002-v1-C01"]["UncheckedReason"]


def test_the_item_hash_identifies_the_text_that_was_reviewed():
    item, review = full_review()
    h1 = as_dict(*results_store_service.review_rows("PH", "r", item, review)[1][0])["ItemSha256"]
    h2 = as_dict(*results_store_service.review_rows("PH", "r", item, review)[1][0])["ItemSha256"]
    changed = item.model_copy(update={"stem": item.stem + " "})
    h3 = as_dict(*results_store_service.review_rows("PH", "r", changed, review)[1][0])["ItemSha256"]
    assert h1 == h2 != h3


# --- provenance ------------------------------------------------------------------------------------

def test_each_run_records_rubric_prompts_and_config_with_secrets_masked(set_config):
    set_config({"DatabasePassword": "hunter2", "Tavily": {"ApiKey": "tvly-secret"},
                "ApplicationInsights": {"ConnectionString": "InstrumentationKey=abc;IngestionEndpoint=x"},
                "AgentModels": {"claim_judge": "claude-sonnet-5-5"}})
    p = results_store_service.run_provenance()
    text = json.dumps(p)
    assert "hunter2" not in text and "tvly-secret" not in text and "InstrumentationKey=abc" not in text
    cfg = json.loads(p["config_json"])
    assert cfg["AgentModels"]["claim_judge"] == "claude-sonnet-5-5" and cfg["DatabasePassword"] == "***"
    assert cfg["Anthropic"]["ApiKey"] == "***" and cfg["LLM"]["Provider"] == "Foundry-Anthropic"
    assert len(p["rubric_sha256"]) == 64 and "routing" in json.loads(p["rubric_json"])
    assert "02_claim_judge" in json.loads(p["prompts_json"])


def test_config_redaction_masks_connection_strings_under_any_key():
    assert config.redacted()["Anthropic"]["ApiKey"] == "***"
    from utils.config_loader import _redact

    assert _redact({"Other": "Server=x;Password=p"}) == {"Other": "***"}
    assert _redact({"Telemetry": {"Enabled": True}}) == {"Telemetry": {"Enabled": True}}


# --- store -----------------------------------------------------------------------------------------

class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        if self.conn.db.fail_next:
            self.conn.db.fail_next -= 1
            raise ConnectionError("login timeout")
        self.conn.pending.append((sql, params))


class FakeConn:
    def __init__(self, db):
        self.db, self.pending = db, []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.db.committed.append(list(self.pending))
        self.pending = []

    def rollback(self):
        self.pending = []

    def close(self):
        pass


class FakeDb:
    def __init__(self, fail_next=0):
        self.fail_next, self.committed, self.connects = fail_next, [], 0

    def connect(self):
        self.connects += 1
        return FakeConn(self)


def store(db, tmp_path, attempts=3):
    return results_store_service.ResultsStore(db.connect, "PH", attempts=attempts, backoff=0,
                                              unsaved_dir=tmp_path / "unsaved")


def test_a_review_is_written_in_one_transaction_after_its_run(tmp_path):
    db = FakeDb()
    s = store(db, tmp_path)
    run = telemetry.start_run("review-items", "review-items ITEM-002")
    s.start_run(run)
    item, review = full_review()
    assert s.save_review(item, review) is True
    telemetry.end_run(0)
    s.end_run(run)
    assert [len(t) for t in db.committed][0] == 1 and "[ReviewRun]" in db.committed[0][0][0]
    assert db.committed[1][0][1][1] == run.run_id  # ItemReview.RunId is the telemetry run id
    assert "UPDATE [PH].[ReviewRun]" in db.committed[2][0][0] and db.committed[2][0][1][3:5] == (1, 0)


def test_a_login_blip_is_retried_with_a_fresh_connection(tmp_path):
    db = FakeDb()
    s = store(db, tmp_path)
    s.start_run(telemetry.start_run("review-items"))
    db.fail_next = 1
    item, review = full_review()
    assert s.save_review(item, review) is True and s.saved == 1 and db.connects == 2


def test_a_review_that_cannot_be_stored_is_kept_as_a_file_and_counted(tmp_path):
    db = FakeDb()
    s = store(db, tmp_path)
    run = telemetry.start_run("review-items")
    s.start_run(run)
    db.fail_next = 99
    item, review = full_review()
    assert s.save_review(item, review) is False
    assert (s.saved, s.unsaved) == (0, 1)
    kept = json.loads(s.unsaved_files[0].read_text(encoding="utf-8"))
    assert kept["run_id"] == run.run_id and ItemReview.model_validate(kept["review"]) == review


def test_a_run_row_that_cannot_be_written_stops_the_run(tmp_path):
    s = store(FakeDb(fail_next=99), tmp_path, attempts=2)
    with pytest.raises(results_store_service.ResultsStoreConfigError, match="db-setup"):
        s.start_run(telemetry.start_run("review-items"))


# --- CLI -------------------------------------------------------------------------------------------

def test_review_commands_save_each_review_and_exit_non_zero_when_one_is_not_stored(tmp_path, monkeypatch):
    db = FakeDb()
    s = store(db, tmp_path)
    monkeypatch.setattr(cli, "_open_results_store", lambda args: s)
    item, review = full_review()

    def command(args):
        save = cli._on_review(args)
        save(item, review)
        db.fail_next = 99
        save(item, review)
        return 0

    args = types.SimpleNamespace(command="review-items", func=command)
    assert cli.run_command(args, ["review-items", "ITEM-002"]) == 1
    assert (s.saved, s.unsaved) == (1, 1)


def test_a_results_store_that_cannot_be_written_stops_before_any_model_call(tmp_path, monkeypatch):
    s = store(FakeDb(fail_next=99), tmp_path, attempts=1)
    monkeypatch.setattr(cli, "_open_results_store", lambda args: s)
    called = []
    args = types.SimpleNamespace(command="review-items", func=lambda a: called.append(1) or 0)
    assert cli.run_command(args, ["review-items", "--all"]) == 2 and not called


def test_an_enabled_store_with_missing_settings_stops_before_any_model_call(set_config):
    set_config({"ResultsStore": {"Enabled": True}, "DatabaseServer": "XXXX"})
    called = []
    args = types.SimpleNamespace(command="review-items", func=lambda a: called.append(1) or 0)
    assert cli.run_command(args, ["review-items", "--all"]) == 2 and not called


def test_switched_off_the_review_still_runs_and_says_it_is_not_stored(caplog):
    args = types.SimpleNamespace(command="review-items", func=lambda a: 0 if cli._on_review(a) is None else 9)
    assert cli.run_command(args, ["review-items", "ITEM-001"]) == 0
    assert "not stored" in caplog.text


def test_the_ddl_uses_the_configured_schema(set_config):
    set_config({"ResultsStore": {"Schema": "Res"}})
    batches = sqlserver_service.ddl_batches(results_store_service.DDL_FILE, results_store_service.schema())
    assert all("PatientHarm" not in b for b in batches)
    assert any("CREATE TABLE [Res].[ItemReview]" in b for b in batches)
    set_config({"ResultsStore": {"Schema": "x]; DROP TABLE y"}})
    with pytest.raises(results_store_service.ResultsStoreConfigError):
        results_store_service.schema()
