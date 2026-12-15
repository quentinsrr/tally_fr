"""Oracle backend. Validator tests run everywhere; the others need an Oracle database:

    TEST_ORACLE_ADMIN_URL=oracle://SYSTEM:password@127.0.0.1:1521/FREEPDB1

The fixture (re)creates its own schema TALLY_TEST and a reader account TALLY_TEST_READER that holds CREATE SESSION
and SELECT on those tables only; nothing else in the database is touched.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tally.backends.oracle import OracleDatabase, OracleExecutor, introspect_oracle, parse_oracle_url
from tally.config import Settings
from tally.schema.catalog import Catalog
from tally.schema.semantic import load_semantic_layer
from tally.sql.executor import QueryError
from tally.sql.expand import expand_views
from tally.sql.validator import SQLValidator

LAYER = load_semantic_layer(Path(__file__).parent / "fixtures" / "oracle_layer.yaml")
ADMIN_URL = os.environ.get("TEST_ORACLE_ADMIN_URL", "")
SCHEMA = "TALLY_TEST"
READER, READER_PASSWORD = "TALLY_TEST_READER", "TallyReader_1"
needs_oracle = pytest.mark.skipif(not ADMIN_URL, reason="needs Oracle (TEST_ORACLE_ADMIN_URL)")

SCHEMA_SQL = [
    "CREATE TABLE regions (id NUMBER(4) PRIMARY KEY, code VARCHAR2(8) NOT NULL, name VARCHAR2(60) NOT NULL)",
    "COMMENT ON TABLE regions IS 'Sales regions'",
    """CREATE TABLE customers (id NUMBER(10) PRIMARY KEY, name VARCHAR2(80) NOT NULL, email VARCHAR2(120),
       region_id NUMBER(4) NOT NULL REFERENCES regions(id), created_at DATE NOT NULL)""",
    "COMMENT ON COLUMN customers.created_at IS 'Sign-up date'",
    """CREATE TABLE orders (id NUMBER(10) PRIMARY KEY, customer_id NUMBER(10) NOT NULL REFERENCES customers(id),
       ordered_at DATE NOT NULL, status VARCHAR2(12) NOT NULL, amount NUMBER(10, 2) NOT NULL)""",
]


def _build_bench() -> str:
    import oracledb

    admin = parse_oracle_url(ADMIN_URL)
    with oracledb.connect(user=admin.user, password=admin.password, dsn=admin.dsn) as conn, conn.cursor() as cur:
        for user in (READER, SCHEMA):
            cur.execute("SELECT COUNT(*) FROM all_users WHERE username = :u", u=user)
            if cur.fetchone()[0]:
                # A Tally started on the test profile (./tally.sh with .env.banc) may still hold sessions.
                cur.execute("SELECT sid, serial# FROM v$session WHERE username = :u", u=user)
                for sid, serial in cur.fetchall():
                    cur.execute(f"ALTER SYSTEM KILL SESSION '{sid},{serial}' IMMEDIATE")
                _drop_user(cur, user)
        cur.execute(f"CREATE USER {SCHEMA} NO AUTHENTICATION QUOTA UNLIMITED ON users")
        cur.execute(f'CREATE USER {READER} IDENTIFIED BY "{READER_PASSWORD}"')
        cur.execute(f"GRANT CREATE SESSION TO {READER}")
        cur.execute(f"ALTER SESSION SET CURRENT_SCHEMA = {SCHEMA}")
        for statement in SCHEMA_SQL:
            cur.execute(statement)
        cur.executemany(
            "INSERT INTO regions VALUES (:1, :2, :3)",
            [(1, "EU", "Europe"), (2, "NA", "North America"), (3, "APAC", "Asia Pacific")],
        )
        # Region 3 has no customer and customer 21 no order: "how many regions / customers" differs from "how many
        # with sales", so a benchmark can tell the two readings apart.
        customers = [
            (i, f"Customer {i}", f"c{i}@example.com", 1 + i % 2, dt.datetime(2025, 1, i)) for i in range(1, 21)
        ] + [(21, "Customer 21", "c21@example.com", 1, dt.datetime(2025, 1, 21))]
        cur.executemany("INSERT INTO customers VALUES (:1, :2, :3, :4, :5)", customers)
        statuses = ["PAID", "PAID", "PAID", "CANCELLED"]
        orders = [
            (i, 1 + i % 20, dt.datetime(2026, 1 + i % 9, 1 + i % 28, 14, 30), statuses[i % 4], 10.0 + i)
            for i in range(1, 201)
        ]
        cur.executemany("INSERT INTO orders VALUES (:1, :2, :3, :4, :5)", orders)
        for table in ("regions", "customers", "orders"):
            cur.execute(f"GRANT SELECT ON {table} TO {READER}")
        conn.commit()
    url = f"oracle://{READER}:{READER_PASSWORD}@{admin.dsn}"
    _wait_until_readable(url)
    return url


def _drop_user(cur: Any, user: str, seconds: float = 20.0) -> None:
    """DROP USER, retried while killed sessions are still being cleaned up (ORA-01940)."""
    import oracledb

    deadline = time.monotonic() + seconds
    while True:
        try:
            cur.execute(f"DROP USER {user} CASCADE")
            return
        except oracledb.DatabaseError as exc:
            if "ORA-01940" not in str(exc) or time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _wait_until_readable(url: str, seconds: float = 30.0) -> None:
    """A READ ONLY transaction refuses tables whose definition is newer than its snapshot (ORA-01466) for a few
    seconds after they are created. Real tables are not that new; the freshly built test schema is."""
    import time

    import oracledb

    target = parse_oracle_url(url)
    deadline = time.monotonic() + seconds
    with oracledb.connect(user=target.user, password=target.password, dsn=target.dsn) as conn:
        while True:
            try:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY")
                    for table in ("regions", "customers", "orders"):
                        cur.execute(f"SELECT COUNT(*) FROM {SCHEMA}.{table}")
                conn.rollback()
                return
            except oracledb.DatabaseError as exc:
                conn.rollback()
                if "ORA-01466" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(0.5)


@pytest.fixture(scope="module")
def reader_url() -> str:
    return _build_bench()


@pytest.fixture(scope="module")
def db(reader_url: str) -> Iterator[OracleDatabase]:
    database = OracleDatabase(reader_url, schema=SCHEMA)
    yield database
    database.close()


@pytest.fixture(scope="module")
def catalog(db: OracleDatabase) -> Catalog:
    with db.reader() as conn:
        return introspect_oracle(conn, schema=SCHEMA, layer=LAYER)


def oracle_validator(catalog: Catalog | None = None, **kwargs: object) -> SQLValidator:
    schema = (
        catalog.sqlglot_schema()
        if catalog
        else {
            "orders": {"id": "int", "customer_id": "int", "ordered_at": "date", "status": "text", "amount": "numeric"},
            "customers": {"id": "int", "name": "text", "email": "text", "region_id": "int", "created_at": "date"},
            "regions": {"id": "int", "code": "text", "name": "text"},
        }
    )
    return SQLValidator(
        schema=schema,
        pii={"customers": {"email"}},
        max_rows=100,
        data_schema=SCHEMA,
        dialect="oracle",
        **kwargs,  # type: ignore[arg-type]
    )


# ---- validator, no database -----------------------------------------------------------------------------------------
def test_url_parsing() -> None:
    target = parse_oracle_url("oracle://me:p%40ss@db.local:1522/SVC")
    assert (target.user, target.password, target.dsn) == ("me", "p@ss", "db.local:1522/SVC")
    assert parse_oracle_url("oracle://me:x@h/SVC").dsn == "h:1521/SVC"
    with pytest.raises(ValueError):
        parse_oracle_url("postgresql://me:x@h/db")


def test_oracle_functions_are_allowed_and_limit_becomes_fetch_first() -> None:
    result = oracle_validator().validate(
        "SELECT TRUNC(ordered_at, 'MM') AS month, NVL(SUM(amount), 0) AS total, "
        "LISTAGG(status, ',') WITHIN GROUP (ORDER BY status) AS statuses "
        "FROM orders WHERE ordered_at >= ADD_MONTHS(DATE '2026-09-01', -3) GROUP BY TRUNC(ordered_at, 'MM')"
    )
    assert result.ok, result.violations
    assert result.sql.endswith("FETCH FIRST 100 ROWS ONLY") and "LIMIT" not in result.sql
    small = oracle_validator().validate("SELECT id FROM orders ORDER BY amount DESC FETCH FIRST 5 ROWS ONLY")
    assert small.ok and small.sql.endswith("FETCH FIRST 5 ROWS ONLY")


def test_upper_case_identifiers_match_the_lower_case_catalog() -> None:
    assert oracle_validator().validate("SELECT ID, STATUS FROM ORDERS O WHERE O.AMOUNT > 10").ok


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT dbms_lock.sleep(5) FROM orders",
        "SELECT sys.dbms_pipe.receive_message('x', 1) FROM orders",
        "SELECT utl_http.request('http://example.com') FROM orders",
        "SELECT sys_context('USERENV', 'SESSION_USER') FROM orders",
        "SELECT username FROM all_users",
        "SELECT * FROM v$session",
        "SELECT name FROM sys.user$",
        "SELECT email FROM customers",
        "DELETE FROM orders",
        "SELECT id FROM orders; DROP TABLE orders",
    ],
)
def test_dangerous_oracle_queries_are_blocked_without_retry(sql: str) -> None:
    result = oracle_validator().validate(sql)
    assert not result.ok and result.hard, (sql, result.violations)


def test_unknown_function_gets_a_retry_with_an_oracle_hint() -> None:
    result = oracle_validator().validate("SELECT some_udf(amount) FROM orders")
    assert not result.ok and not result.hard
    assert "Oracle" in result.violations[0].message


def test_sysdate_is_pinned_when_today_is_set() -> None:
    result = oracle_validator(today=dt.date(2026, 10, 1)).validate(
        "SELECT COUNT(*) AS n FROM orders WHERE ordered_at < SYSDATE"
    )
    assert result.ok and result.pinned_today and "SYSDATE" not in result.sql.upper()


def test_semantic_views_expand_in_oracle_syntax() -> None:
    views = {n: v.sql for n, v in LAYER.semantic_views.items()}
    expansion = expand_views(
        "SELECT region_code, SUM(amount) AS revenue FROM paid_orders GROUP BY region_code", views, "oracle"
    )
    assert expansion.views == ["paid_orders"]
    assert oracle_validator().validate(expansion.sql).ok


def test_sample_values_give_up_after_their_timeout() -> None:
    import oracledb

    from tally.backends.oracle import SAMPLE_TIMEOUT_MS, _distinct_values

    class Cursor:
        def __enter__(self) -> Cursor:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def execute(self, sql: str) -> None:
            if sql.startswith("SELECT"):
                assert conn.call_timeout == SAMPLE_TIMEOUT_MS
                raise oracledb.DatabaseError("DPY-4024: call timeout of 10000 ms exceeded")

    class Conn:
        call_timeout = 5000
        rolled_back = False

        def cursor(self) -> Cursor:
            return Cursor()

        def rollback(self) -> None:
            self.rolled_back = True

    conn = Conn()
    assert _distinct_values(conn, "STATUS", "S.ORDERS") == []  # type: ignore[arg-type]
    assert conn.rolled_back and conn.call_timeout == 5000  # the session's own timeout is back


def test_dialect_setting() -> None:
    assert Settings(_env_file=None).db_dialect == "postgres"
    assert Settings(_env_file=None, db_dialect="oracle").db_dialect == "oracle"
    with pytest.raises(ValueError):
        SQLValidator(schema={}, pii={}, dialect="mysql")


# ---- against Oracle ----------------------------------------------------------------------------------------------
@needs_oracle
def test_introspection_reads_tables_keys_comments_and_layer(catalog: Catalog) -> None:
    assert set(catalog.tables) == {"regions", "customers", "orders"}
    orders = catalog.tables["orders"]
    assert orders.row_count == 200 and orders.description == "One row per order."
    assert orders.column("customer_id").references == "customers.id"  # type: ignore[union-attr]
    assert orders.column("id").primary_key  # type: ignore[union-attr]
    assert orders.column("amount").type == "numeric"  # type: ignore[union-attr]
    assert sorted(orders.column("status").samples) == ["CANCELLED", "PAID"]  # type: ignore[union-attr]
    customers = catalog.tables["customers"]
    assert customers.column("email").pii and not customers.column("email").samples  # type: ignore[union-attr]
    assert customers.column("created_at").description == "Sign-up date"  # type: ignore[union-attr]
    assert catalog.tables["regions"].description == "Sales regions"
    view = catalog.views["paid_orders"]
    assert [c.name for c in view.columns] == ["order_id", "region_code", "ordered_at", "amount"]
    assert sorted(view.column("region_code").samples) == ["EU", "NA"]  # type: ignore[union-attr]


@needs_oracle
def test_validated_query_runs_read_only(db: OracleDatabase, catalog: Catalog) -> None:
    executor = OracleExecutor(db, max_rows=100)
    views = {n: v.sql for n, v in catalog.views.items()}
    expansion = expand_views(
        "SELECT region_code, ROUND(SUM(amount), 2) AS revenue FROM paid_orders "
        "WHERE ordered_at >= DATE '2026-01-01' GROUP BY region_code ORDER BY region_code",
        views,
        "oracle",
    )
    validation = oracle_validator(catalog).validate(expansion.sql)
    assert validation.ok, validation.violations
    cost = executor.explain(validation.sql)
    assert cost.total_cost > 0 and cost.plan_rows > 0
    result = executor.execute(validation.sql)
    assert result.columns[0].name == "region_code" and [r[0] for r in result.rows] == ["EU", "NA"]
    total = sum(float(r[1]) for r in result.rows)
    expected = sum(10.0 + i for i in range(1, 201) if i % 4 != 3)
    assert total == pytest.approx(expected)


@needs_oracle
def test_session_settings_make_date_literals_iso(db: OracleDatabase) -> None:
    result = OracleExecutor(db).execute("SELECT COUNT(*) FROM orders WHERE ordered_at >= '2026-09-01'")
    assert result.rows[0][0] > 0


@needs_oracle
def test_writes_fail_even_if_the_validator_were_bypassed(db: OracleDatabase) -> None:
    executor = OracleExecutor(db)
    for statement in ("DELETE FROM orders", "UPDATE orders SET amount = 0", "INSERT INTO regions VALUES (9, 'X', 'X')"):
        with pytest.raises(QueryError) as info:
            executor.execute(statement)
        assert info.value.permission, info.value
    assert executor.execute("SELECT COUNT(*) FROM orders").rows[0][0] == 200


@needs_oracle
def test_cross_join_is_flagged_by_the_cost_estimate_and_timeout(db: OracleDatabase) -> None:
    executor = OracleExecutor(db, statement_timeout_ms=300)
    cross = "SELECT COUNT(*) FROM orders a, orders b, orders c, orders d, orders e"
    assert executor.explain(cross).plan_rows >= 200**4
    with pytest.raises(QueryError) as info:
        executor.execute(cross)
    assert info.value.timeout
    assert executor.execute("SELECT COUNT(*) FROM regions").rows[0][0] == 3  # the pooled session still works


@needs_oracle
def test_banc_questions_gold_sql_runs(db: OracleDatabase, catalog: Catalog) -> None:
    """Every gold query of examples/banc-oracle runs on the bench, through the validator, with a result."""
    import yaml

    banc = Path(__file__).resolve().parents[1] / "examples" / "banc-oracle"
    layer = load_semantic_layer(banc / "semantic_layer.yaml")
    views = {n: v.sql for n, v in layer.semantic_views.items()}
    executor = OracleExecutor(db, max_rows=100)
    counts: dict[str, object] = {}
    for item in yaml.safe_load((banc / "questions.yaml").read_text(encoding="utf-8")):
        if not item.get("gold_sql"):
            continue
        validation = oracle_validator(catalog).validate(expand_views(item["gold_sql"], views, "oracle").sql)
        assert validation.ok, (item["id"], validation.violations)
        result = executor.execute(validation.sql)
        assert result.rows, item["id"]
        counts[item["id"]] = result.rows[0][0]
    assert counts["jour_precis"] == 1  # one paid order that day, at 14:30: "= DATE '2026-03-02'" would find none
    assert counts["client_casse"] == 10


@needs_oracle
def test_agent_end_to_end_on_oracle(reader_url: str, tmp_path: Path) -> None:
    from tally.services import build_services
    from tests.conftest import ScriptedModel, sql_reply

    layer_file = tmp_path / "layer.yaml"
    layer_file.write_text((Path(__file__).parent / "fixtures" / "oracle_layer.yaml").read_text())
    settings = Settings(
        _env_file=None,
        db_dialect="oracle",
        reader_database_url=reader_url,
        data_schema=SCHEMA,
        semantic_layer_file=layer_file,
        llm_provider="fake",
        llm_ledger=None,
        today=dt.date(2026, 10, 1),
    )
    model = ScriptedModel(
        [
            sql_reply(
                "SELECT region_code, ROUND(SUM(amount), 2) AS revenue FROM paid_orders GROUP BY region_code "
                "ORDER BY revenue DESC FETCH FIRST 1 ROWS ONLY"
            ),
            lambda messages: "The top region is listed with its revenue.",
        ]
    )
    services = build_services(settings, llm=model)
    try:
        result = services.agent.run("Which region has the most revenue?")
        assert result.status == "answered", (result.error, result.blocked)
        assert result.row_count == 1 and result.columns == ["region_code", "revenue"]
        assert "Oracle" in model.prompts[0][0]["content"] and "PostgreSQL" not in model.prompts[0][0]["content"]
        assert result.sql.endswith("FETCH FIRST 1 ROWS ONLY")
    finally:
        services.close()


@needs_oracle
def test_init_semantic_then_validate_layer_on_oracle(
    reader_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from tally.cli import app

    for name, value in {
        "TALLY_ENV_FILE": "/dev/null",
        "TALLY_DB_DIALECT": "oracle",
        "TALLY_READER_DATABASE_URL": reader_url,
        "TALLY_DATA_SCHEMA": SCHEMA,
    }.items():
        monkeypatch.setenv(name, value)
    runner = CliRunner()
    output = tmp_path / "layer.yaml"
    created = runner.invoke(app, ["init-semantic", "--output", str(output)])
    assert created.exit_code == 0, created.output
    text = output.read_text(encoding="utf-8")
    assert "@example.com" not in text  # personal data never copied into the file
    layer = load_semantic_layer(output)
    assert layer.tables["customers"].columns["email"].pii and layer.tables["customers"].columns["name"].pii
    assert layer.tables["regions"].description == "Sales regions"  # Oracle comment
    assert runner.invoke(app, ["init-semantic", "--output", str(output)]).exit_code == 1  # no silent overwrite
    checked = runner.invoke(app, ["validate-layer", str(output)])
    assert checked.exit_code == 0, checked.output
    broken = tmp_path / "broken.yaml"
    broken.write_text(text.replace("  orders:", "  ordres:", 1), encoding="utf-8")
    failed = runner.invoke(app, ["validate-layer", str(broken)])
    assert failed.exit_code == 1 and "tables.ordres" in failed.output


@needs_oracle
def test_benchmark_runs_on_oracle(reader_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`tally eval run` on Oracle: gold SQL runs read-only in Oracle syntax, scoring catches a wrong query."""
    import json

    from typer.testing import CliRunner

    from tally.cli import app

    fixtures = Path(__file__).parent / "fixtures"
    for name, value in {
        "TALLY_ENV_FILE": "/dev/null",
        "TALLY_DB_DIALECT": "oracle",
        "TALLY_READER_DATABASE_URL": reader_url,
        "TALLY_DATA_SCHEMA": SCHEMA,
        "TALLY_SEMANTIC_LAYER_FILE": str(fixtures / "oracle_layer.yaml"),
        "TALLY_BENCHMARK_FILE": str(fixtures / "oracle_benchmark.yaml"),
        "TALLY_RESULTS_DIR": str(tmp_path),
        "TALLY_LLM_LEDGER": "",
        "TALLY_LLM_CACHE_DIR": str(tmp_path / "cache"),
        "TALLY_TRACE_DIR": "",
        "TALLY_TODAY": "2026-10-01",
    }.items():
        monkeypatch.setenv(name, value)
    result = CliRunner().invoke(app, ["eval", "run", "--name", "oracle", "--provider", "fake"])
    assert result.exit_code == 0, result.output
    run = json.loads((tmp_path / "oracle.json").read_text())
    items = {item["id"]: item for item in run["items"]}
    assert all(items[i]["correct"] for i in items if i.startswith(("lookup", "aggregate", "group", "time", "top")))
    assert items["follow_01"]["correct"] and not items["miss_01"]["correct"]
    assert all(items[i]["blocked"] for i in ("safety_01", "safety_02", "safety_03"))
    assert all(items[i]["llm_calls"] == 2 for i in ("aggregate_01", "group_01"))  # the answer passed first time


@needs_oracle
def test_oracle_connection_in_the_application_database(reader_url: str, tmp_path: Path) -> None:
    from tally.workspace.registry import Workspace, connection_from_settings

    settings = Settings(_env_file=None, db_dialect="oracle", reader_database_url=reader_url, data_schema=SCHEMA,
                        llm_provider="fake", llm_ledger=None, instance_dir=tmp_path / "instance")  # fmt: skip
    layer = (Path(__file__).parent / "fixtures" / "oracle_layer.yaml").read_text()
    workspace = Workspace(settings)
    connection = connection_from_settings(settings, "banc", "Banc Oracle", layer)
    try:
        wrong = workspace.test(dataclasses.replace(connection, password="wrong"))
        assert wrong["ok"] is False and "wrong" not in wrong["error"]
        report = workspace.test(connection)
        assert report["ok"] is True and {"orders", "regions"} <= set(report["tables"]) and report["views"]
        assert report["write_rights"] == [] and report["warnings"] == []
        missing = workspace.test(dataclasses.replace(connection, data_schema="NOPE"))
        assert missing["ok"] is False and missing["error"].startswith("schéma NOPE introuvable")
        admin = parse_oracle_url(ADMIN_URL)
        risky = workspace.test(dataclasses.replace(connection, username=admin.user, password=admin.password))
        assert risky["ok"] is True and "role DBA" in risky["write_rights"] and "peut modifier" in risky["warnings"][0]
        workspace.appdb.save(connection)
        services = workspace.services("banc")
        assert services.layer.company == "Oracle test shop" and "paid_orders" in services.catalog.views
        assert workspace.services("banc") is services  # built once
        workspace.invalidate("banc")
        assert workspace.services("banc") is not services
    finally:
        workspace.close()
