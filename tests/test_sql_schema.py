"""The shared database: this project's tables live in a schema of their own."""

import pytest

from services import results_store_service, sqlserver_service, telemetry_sql_service

OURS = {"AiRun", "AiInteraction", "AiToolCall", "ReviewRun", "ItemReview", "ReviewClaim", "ItemFinding",
        "ReviewDecision", "SourceDocument", "ItemSourceLink"}


class FakeCursor:
    def __init__(self, tables):
        self.tables, self.sql = tables, []

    def execute(self, sql, *params):
        self.sql.append((sql, params))

    def fetchall(self):
        return [(t,) for t in self.tables]


def test_the_ddl_scripts_declare_exactly_our_tables():
    assert sqlserver_service.owned_tables(telemetry_sql_service.DDL_FILE.parent) == OURS


@pytest.mark.parametrize("existing", [set(), {"AiRun", "ReviewDecision"}, OURS])
def test_setup_goes_ahead_in_an_empty_schema_or_one_holding_only_our_tables(existing):
    cur = FakeCursor(existing)
    sqlserver_service.check_schema_is_ours(cur, "PatientHarm", OURS)
    assert cur.sql[0][1] == ("PatientHarm",)


def test_setup_refuses_a_schema_that_holds_other_applications_tables():
    with pytest.raises(sqlserver_service.SchemaNotOurs) as exc:
        sqlserver_service.check_schema_is_ours(FakeCursor(OURS | {"Activity", "Alert"}), "dbo", OURS)
    assert "[dbo]" in str(exc.value) and "Activity" in str(exc.value) and "AiRun" not in str(exc.value)


def test_run_ddl_checks_the_schema_before_creating_anything(monkeypatch):
    class Conn:
        def __init__(self):
            self.cur = FakeCursor({"SomeoneElses"})

        def cursor(self):
            return self.cur

        def commit(self):
            raise AssertionError("nothing may be committed")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    conn = Conn()
    monkeypatch.setattr(sqlserver_service, "connect", lambda app: conn)
    with pytest.raises(sqlserver_service.SchemaNotOurs):
        sqlserver_service.run_ddl(results_store_service.DDL_FILE, "PatientHarm")
    assert len(conn.cur.sql) == 1  # only the check ran

