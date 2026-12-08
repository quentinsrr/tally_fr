"""Several schemas in one database: what the validator lets through and what it refuses (no database needed)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest

from tally.config import Settings
from tally.sql.validator import SQLValidator

from .conftest import make_settings

SCHEMA = {
    "sejours": {"id": "number", "patient_id": "number", "unite": "varchar2", "duree": "number"},
    "zpat.patients": {"id": "number", "nom": "varchar2", "annee_naissance": "number", "sexe": "varchar2"},
    "zpat.sejours": {"id": "number", "code": "varchar2"},  # same name as a table of the data schema
    "ref.unites": {"code": "varchar2", "libelle": "varchar2"},
}
PII = {"zpat.patients": ["nom"]}


@pytest.fixture(params=["oracle", "postgres"])
def validator(request: pytest.FixtureRequest) -> SQLValidator:
    return SQLValidator(schema=SCHEMA, pii=PII, data_schema="eds", extra_schemas=["zpat", "ref"],
                        dialect=request.param)  # fmt: skip


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT s.unite, COUNT(*) AS n FROM sejours s GROUP BY s.unite",
        "SELECT p.sexe, COUNT(*) AS n FROM sejours s JOIN zpat.patients p ON p.id = s.patient_id GROUP BY p.sexe",
        "SELECT u.libelle, AVG(s.duree) AS dms FROM eds.sejours s"
        " JOIN ref.unites u ON u.code = s.unite GROUP BY u.libelle",
        "SELECT code FROM zpat.sejours",
        "SELECT annee_naissance FROM zpat.patients",
    ],
)
def test_queries_across_the_declared_schemas_pass(validator: SQLValidator, sql: str) -> None:
    result = validator.validate(sql)
    assert result.ok, result.violations


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT nom FROM zpat.patients", "pii_column"),
        ("SELECT p.nom FROM sejours s JOIN zpat.patients p ON p.id = s.patient_id", "pii_column"),
        ("SELECT x.nom FROM (SELECT * FROM zpat.patients) x", "pii_column"),
        ("SELECT * FROM zpat.patients", "pii_via_star"),
        ("SELECT id FROM autre.patients", "schema_not_allowed"),
        ("SELECT id FROM sys.dba_users", "system_table"),
        ("SELECT id FROM patients", "unknown_table"),  # unqualified = the data schema, where there is no such table
        ("SELECT code FROM sejours", "unknown_column"),  # unqualified sejours is eds.sejours, not zpat.sejours
        ("SELECT id FROM ref.patients", "unknown_table"),
    ],
)
def test_refusals_hold_across_schemas(validator: SQLValidator, sql: str, code: str) -> None:
    result = validator.validate(sql)
    assert not result.ok and code in {v.code for v in result.violations}, result.violations


def test_tables_are_reported_with_their_schema(validator: SQLValidator) -> None:
    result = validator.validate("SELECT p.sexe FROM sejours s JOIN zpat.patients p ON p.id = s.patient_id")
    assert result.tables == ["sejours", "zpat.patients"]
    assert "zpat.patients.sexe" in result.columns


def test_one_schema_behaves_as_before() -> None:
    single = SQLValidator(schema={"orders": {"id": "int"}}, pii={}, data_schema="public")
    assert single.validate("SELECT id FROM public.orders").ok
    refused = single.validate("SELECT id FROM other.orders")
    assert [v.code for v in refused.violations] == ["schema_not_allowed"]


# ---- the catalog of several schemas (no database) ------------------------------------------------------------------


def test_merge_prefixes_extra_tables_and_keeps_cross_schema_joins() -> None:
    from tally.schema.catalog import Catalog, ColumnInfo, TableInfo, merge_schemas, schema_layer
    from tally.schema.semantic import parse_semantic_layer

    layer = parse_semantic_layer(
        """
tables:
  zpat.patients: {columns: {nom: {pii: true}}}
  zpat.archives: {allowed: false}
joins:
  - [sejours.patient_id, zpat.patients.id]
  - [zpat.sejours.patient_id, zpat.patients.id]
"""
    )
    sub = schema_layer(layer, "zpat")
    assert set(sub.tables) == {"patients", "archives"} and sub.joins == [("sejours.patient_id", "patients.id")]
    assert sub.tables["patients"].columns["nom"].pii and not sub.tables["archives"].allowed

    primary = Catalog(tables={"sejours": TableInfo("sejours", [ColumnInfo("patient_id", "int")])}, views={})
    extra = Catalog(
        tables={
            "patients": TableInfo("patients", [ColumnInfo("id", "int"), ColumnInfo("nom", "text", pii=True)]),
            "sejours": TableInfo("sejours", [ColumnInfo("patient_id", "int", references="patients.id")]),
        },
        views={},
        joins=[("sejours.patient_id", "patients.id")],
    )
    merged = merge_schemas(primary, {"zpat": extra}, layer)
    assert set(merged.tables) == {"sejours", "zpat.patients", "zpat.sejours"}
    assert merged.pii == {"zpat.patients": {"nom"}}
    assert merged.tables["zpat.sejours"].columns[0].references == "zpat.patients.id"
    assert merged.tables["sejours"].columns[0].references == "zpat.patients.id"
    assert ("sejours.patient_id", "zpat.patients.id") in merged.joins
    assert ("zpat.sejours.patient_id", "zpat.patients.id") in merged.joins


def test_connection_keeps_its_extra_schemas_and_refuses_odd_names(tmp_path: Path) -> None:
    from cryptography.fernet import Fernet

    from tally.workspace.appdb import AppDatabase, Connection
    from tally.workspace.secrets import SecretBox

    path = tmp_path / "tally.db"
    with sqlite3.connect(path) as old:  # a database created before the column existed
        old.execute(
            "CREATE TABLE connections (id TEXT PRIMARY KEY, name TEXT NOT NULL, dialect TEXT NOT NULL,"
            " host TEXT NOT NULL, port INTEGER NOT NULL, database TEXT NOT NULL,"
            " username TEXT NOT NULL, password_enc TEXT NOT NULL"
            " DEFAULT '', data_schema TEXT NOT NULL, layer_yaml TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,"
            " updated_at TEXT NOT NULL)"
        )
        old.execute("INSERT INTO connections VALUES ('a', 'A', 'oracle', 'h', 1521, 'S', 'u', '', 'APP', '', '', '')")
    appdb = AppDatabase(path, SecretBox(Fernet.generate_key().decode()))
    assert appdb.get("a").extra_schemas == []  # type: ignore[union-attr]
    base = {"id": "b", "name": "B", "dialect": "postgres", "host": "h", "port": 5432, "database": "d", "username": "u"}
    appdb.save(Connection(**base, data_schema="public", extra_schemas=["ref", "finance"]))  # type: ignore[arg-type]
    assert appdb.get("b").extra_schemas == ["ref", "finance"]  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="schema"):
        appdb.save(Connection(**base, data_schema="public", extra_schemas=['ref"; DROP']))  # type: ignore[arg-type]


# ---- for real, on PostgreSQL ---------------------------------------------------------------------------------------


@pytest.fixture
def two_schemas(seeded: Settings) -> Iterator[None]:
    """Two extra schemas next to the demo: tally_ref (granted, with its own `orders`) and tally_pat (patients, the
    name column not granted), plus tally_secret that the reader may read but no connection lists."""
    with psycopg.connect(seeded.database_url, autocommit=True) as conn:
        for schema in ("tally_ref", "tally_pat", "tally_secret"):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.execute(f"CREATE SCHEMA {schema}")
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO {seeded.reader_role}")
        conn.execute("CREATE TABLE tally_ref.orders (code text PRIMARY KEY, label text)")
        conn.execute("INSERT INTO tally_ref.orders VALUES ('A', 'alpha'), ('B', 'beta')")
        conn.execute("CREATE TABLE tally_pat.patients (id int PRIMARY KEY, nom text, sexe text)")
        conn.execute("INSERT INTO tally_pat.patients VALUES (1, 'Durand', 'F'), (2, 'Martin', 'M')")
        conn.execute("CREATE TABLE tally_secret.keys (id int, secret text)")
        conn.execute(f"GRANT SELECT ON tally_ref.orders, tally_secret.keys TO {seeded.reader_role}")
        conn.execute(f"GRANT SELECT (id, sexe) ON tally_pat.patients TO {seeded.reader_role}")
    yield
    with psycopg.connect(seeded.database_url, autocommit=True) as conn:
        for schema in ("tally_ref", "tally_pat", "tally_secret"):
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


@pytest.mark.db
def test_a_connection_with_extra_schemas_end_to_end(two_schemas: None, seeded: Settings, tmp_path: Path) -> None:
    from tally.workspace.appdb import Connection
    from tally.workspace.registry import Workspace

    target = urlsplit(seeded.database_url)
    workspace = Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False))
    connection = Connection(
        id="multi", name="Multi", dialect="postgres", host=target.hostname or "", port=target.port or 5432,
        database=target.path.strip("/"), username=seeded.reader_role, password=seeded.reader_password,
        data_schema=seeded.data_schema, extra_schemas=["tally_ref", "tally_pat"],
        layer_yaml="tables:\n  tally_pat.patients: {columns: {sexe: {pii: true}}}\n"
        "joins:\n  - [orders.order_id, tally_ref.orders.code]\n",
    )  # fmt: skip
    test = workspace.test(connection)
    assert test["ok"] and {"orders", "tally_ref.orders", "tally_pat.patients"} <= set(test["tables"])
    assert not any(t.startswith("tally_secret") for t in test["tables"]) and test["warnings"] == []
    workspace.appdb.save(connection)
    services = workspace.services("multi")
    try:
        assert services.catalog.pii == {"tally_pat.patients": {"sexe"}}
        assert services.catalog.tables["tally_pat.patients"].column("nom") is None  # not granted: not even seen

        def run(sql: str) -> list[tuple[object, ...]]:
            checked = services.validator.validate(sql)
            assert checked.ok, checked.violations
            return [tuple(r) for r in services.executor.execute(checked.sql).rows]

        assert run("SELECT label FROM tally_ref.orders ORDER BY code") == [("alpha",), ("beta",)]
        assert run("SELECT COUNT(id) AS n FROM tally_pat.patients") == [(2,)]
        assert run("SELECT COUNT(*) AS n FROM orders")[0][0] > 2  # unqualified = the demo's orders, not tally_ref's
        for sql, code in [
            ("SELECT nom FROM tally_pat.patients", "unknown_column"),
            ("SELECT sexe FROM tally_pat.patients", "pii_column"),
            ("SELECT * FROM tally_pat.patients", "pii_via_star"),
            ("SELECT secret FROM tally_secret.keys", "schema_not_allowed"),
        ]:
            assert code in {v.code for v in services.validator.validate(sql).violations}, sql
    finally:
        workspace.close()

    two = Connection(**{**connection.__dict__, "extra_schemas": ["tally_ref", "absent"]})
    missing = workspace.test(two)
    assert missing["ok"] is False and "absent" in missing["error"]
