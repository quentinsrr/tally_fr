"""Exposing tables and marking personal data from the web UI: the semantic layer is rewritten, then enforced."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.config import Settings
from tally.schema.semantic import parse_semantic_layer
from tally.workspace.layer_edit import apply_exposure
from tally.workspace.registry import Workspace

from .conftest import LUMORA, make_settings
from .test_workspace import _pg_form

LAYER = """\
version: 1
company: Shop
tables:
  customers:
    description: People who buy.
    columns:
      email: {description: E-mail, pii: true}
      name: Full name
"""


def test_apply_exposure_keeps_the_rest_of_the_layer() -> None:
    text = apply_exposure(LAYER, {"customers": {"allowed": True, "pii": ["name"]}, "orders": {"allowed": False}})
    layer = parse_semantic_layer(text)
    assert layer.company == "Shop" and layer.tables["customers"].description == "People who buy."
    columns = layer.tables["customers"].columns
    assert columns["name"].pii and columns["name"].description == "Full name"
    assert not columns["email"].pii and columns["email"].description == "E-mail"
    assert layer.tables["orders"].allowed is False
    # Back to the defaults: the orders entry disappears, descriptions go back to the shorthand.
    again = yaml.safe_load(apply_exposure(text, {"orders": {"allowed": True}, "customers": {"pii": []}}))
    assert "orders" not in again["tables"] and again["tables"]["customers"]["columns"]["name"] == "Full name"
    assert yaml.safe_load(apply_exposure("", {"t": {"allowed": False}})) == {
        "version": 1,
        "tables": {"t": {"allowed": False}},
    }


def test_descriptions_and_synonyms_are_written_and_removed() -> None:
    text = apply_exposure(
        LAYER,
        {
            "customers": {
                "description": "  Les clients\n qui achètent. ",
                "synonyms": ["clients", "acheteurs", "clients", " "],
                "column_descriptions": {"name": "Nom complet", "email": "", "country_code": "Pays (ISO)"},
                "pii": ["email"],
            },
            "orders": {"description": "Commandes", "synonyms": []},
        },
    )
    data = yaml.safe_load(text)
    customers = data["tables"]["customers"]
    assert customers["description"] == "Les clients qui achètent."
    assert customers["synonyms"] == ["clients", "acheteurs"]
    assert customers["columns"] == {"email": {"pii": True}, "name": "Nom complet", "country_code": "Pays (ISO)"}
    assert data["tables"]["orders"] == {"description": "Commandes"}
    # None / missing = unchanged; empty = removed.
    again = yaml.safe_load(apply_exposure(text, {"customers": {"pii": ["email"], "description": None}}))
    assert again["tables"]["customers"]["description"] == "Les clients qui achètent."
    cleared = yaml.safe_load(apply_exposure(text, {"orders": {"description": ""}}))
    assert "orders" not in cleared["tables"]


@pytest.fixture
def client(seeded: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(instance_dir=tmp_path / "instance", seed_demo=False)
    workspace = Workspace(settings)
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    with TestClient(create_app(settings=settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"})
        c.post("/api/connections", json=_pg_form())
        layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
        assert c.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"]
        yield c


@pytest.mark.db
def test_hidden_tables_and_marked_columns_are_refused(client: TestClient) -> None:
    tables = {t["name"]: t for t in client.get("/api/connections/lumora/tables").json()["tables"]}
    assert "campaigns" in tables and tables["campaigns"]["allowed"] is True
    customers = {c["name"]: c for c in tables["customers"]["columns"]}
    assert "email" not in customers  # no SELECT grant on it: the reader does not even see the column
    assert customers["id"]["pii"] is False and customers["id"]["granted"] is True and not customers["id"]["suggested"]
    assert client.post("/api/validate", json={"sql": "SELECT name FROM campaigns"}).json()["ok"] is True
    assert client.post("/api/validate", json={"sql": "SELECT country_code FROM customers"}).json()["ok"] is True

    pii = [c for c, v in customers.items() if v["pii"]] + ["country_code"]
    body = {"tables": {"campaigns": {"allowed": False}, "customers": {"pii": pii}}}
    saved = client.put("/api/connections/lumora/tables", json=body).json()
    assert {k: saved[k] for k in ("ok", "saved", "problems")} == {"ok": True, "saved": True, "problems": []}
    # Marked here, but still granted in the database: saved, with a warning naming it.
    assert [w.split(":")[0] for w in saved["warnings"]] == ["tables.customers.columns.country_code"]
    hidden = client.post("/api/validate", json={"sql": "SELECT name FROM campaigns"}).json()
    assert hidden["ok"] is False and hidden["violations"][0]["code"] == "unknown_table"
    marked = client.post("/api/validate", json={"sql": "SELECT country_code FROM customers"}).json()
    assert marked["ok"] is False and any(v["code"] == "pii_column" for v in marked["violations"])
    listed = {t["name"]: t for t in client.get("/api/connections/lumora/tables").json()["tables"]}
    assert listed["campaigns"]["allowed"] is False  # still listed, so it can be exposed again
    layer = parse_semantic_layer(client.get("/api/connections/lumora/layer").json()["yaml"])
    assert layer.metrics and layer.semantic_views  # the rest of the layer is intact
    # Hiding a table a semantic view reads is refused, with the reason.
    view_table = next(iter(sorted(t for t in ("orders", "order_items", "refunds") if t in listed)))
    refused = client.put("/api/connections/lumora/tables", json={"tables": {view_table: {"allowed": False}}}).json()
    assert refused["saved"] is False and any(f"hidden table {view_table}" in p for p in refused["problems"])


@pytest.mark.db
def test_layer_versions_dry_run_and_restore(client: TestClient) -> None:
    base = "/api/connections/lumora/layer"
    first = client.get(f"{base}/versions").json()["versions"]
    assert [v["source"] for v in first] == ["editor"] and first[0]["author"] == "chef"
    original = client.get(base).json()["yaml"]

    checked = client.put(base, json={"yaml": original + "\njoins: [[orders.nope, customers.id]]\n", "dry_run": True})
    assert checked.json()["saved"] is False and checked.json()["problems"]
    fine = client.put(base, json={"yaml": original, "dry_run": True}).json()
    assert fine == {"ok": True, "saved": False, "problems": [], "warnings": []}
    assert len(client.get(f"{base}/versions").json()["versions"]) == 1  # a check saves nothing

    body = {"tables": {"customers": {"description": "Les clients", "synonyms": ["acheteurs"]}}}
    assert client.put("/api/connections/lumora/tables", json=body).json()["saved"]
    tables = {t["name"]: t for t in client.get("/api/connections/lumora/tables").json()["tables"]}
    assert tables["customers"]["description"] == "Les clients" and tables["customers"]["synonyms"] == ["acheteurs"]
    versions = client.get(f"{base}/versions").json()["versions"]
    assert [v["source"] for v in versions] == ["tables", "editor"] and versions[0]["lines"] > 10

    restored = client.post(f"{base}/versions/{versions[1]['id']}/restore", json={}).json()
    assert restored["saved"] is True and client.get(base).json()["yaml"] == original
    assert client.get(f"{base}/versions").json()["versions"][0]["source"] == f"restore:{versions[1]['id']}"
    assert client.get(f"{base}/versions/{versions[0]['id']}").json()["yaml"] != original
    assert client.get(f"{base}/versions/99999").status_code == 404
    # Saving the same text again adds no version.
    count = len(client.get(f"{base}/versions").json()["versions"])
    client.put(base, json={"yaml": original})
    assert len(client.get(f"{base}/versions").json()["versions"]) == count
    assert client.delete("/api/connections/lumora").status_code == 204  # versions go with the connection


def test_table_notes_reach_the_model_prompt() -> None:
    from tally.schema.catalog import Catalog, ColumnInfo, TableInfo
    from tally.schema.retrieval import RetrievedContext, render_context

    text = apply_exposure(
        LAYER,
        {"customers": {"notes": [" Toujours exclure   is_test_account = 1. ", "", "Pays en ISO 2."],
                       "column_descriptions": {"country_code": "Code pays ISO 3166-1"}}},
    )  # fmt: skip
    layer = parse_semantic_layer(text)
    meta = layer.tables["customers"]
    assert meta.notes == ["Toujours exclure is_test_account = 1.", "Pays en ISO 2."]
    assert (
        yaml.safe_load(apply_exposure(text, {"customers": {"notes": []}}))["tables"]["customers"].get("notes") is None
    )

    table = TableInfo(
        "customers",
        [ColumnInfo("country_code", "text", description=meta.columns["country_code"].description)],
        notes=meta.notes,
    )
    catalog = Catalog(tables={"customers": table}, views={}, layer=layer)
    prompt = render_context(catalog, RetrievedContext(tables=["customers"], views=[], metrics=[], joins=[]))
    assert "  NOTE: Toujours exclure is_test_account = 1." in prompt
    assert "Code pays ISO 3166-1" in prompt


VIEW_LAYER = """\
version: 1
rules: [Old rule]
semantic_views:
  paid:
    description: Paid orders.
    columns: {order_id: Order}
    sql: SELECT id AS order_id FROM orders WHERE status = 'PAID'
tables:
  customers: {description: People who buy.}
"""


def test_vocabulary_round_trip_keeps_tables_and_reaches_the_prompt() -> None:
    from tally.schema.catalog import Catalog, TableInfo
    from tally.schema.retrieval import RetrievedContext, render_context
    from tally.workspace.layer_edit import apply_vocabulary, vocabulary

    current = vocabulary(parse_semantic_layer(VIEW_LAYER))
    assert current["rules"] == ["Old rule"] and current["semantic_views"][0]["name"] == "paid"
    view = {**current["semantic_views"][0], "notes": [" Une ligne  = une commande payée. ", ""],
            "sql": "SELECT id AS order_id\nFROM orders\nWHERE status = 'PAID'"}  # fmt: skip
    text = apply_vocabulary(
        VIEW_LAYER,
        {
            "rules": ["Le CA ne compte que les commandes payées.", " "],
            "synonyms": [{"term": "revenue", "words": ["CA", "ventes"]}, {"term": "", "words": ["x"]}],
            "metrics": [{"name": "ca", "description": "Chiffre d'affaires", "synonyms": [], "view": "paid",
                         "sql": "COUNT(*)"}],
            "semantic_views": [view],
            "joins": [["orders.customer_id", "customers.id"]],
        },
    )  # fmt: skip
    assert "sql: |" in text  # multi-line SQL stays readable
    layer = parse_semantic_layer(text)
    assert layer.rules == ["Le CA ne compte que les commandes payées."]
    assert layer.synonyms == {"revenue": ["CA", "ventes"]}
    assert layer.metrics["ca"].view == "paid" and layer.joins == [("orders.customer_id", "customers.id")]
    assert layer.semantic_views["paid"].notes == ["Une ligne = une commande payée."]
    assert layer.tables["customers"].description == "People who buy."  # untouched
    assert parse_semantic_layer(apply_vocabulary(text, {"rules": []})).rules == []
    assert parse_semantic_layer(apply_vocabulary(text, {"rules": None})).rules  # None = unchanged
    with pytest.raises(ValueError):
        apply_vocabulary(text, {"metrics": [{"name": "bad name", "description": "", "synonyms": [], "sql": "1"}]})

    paid = TableInfo("paid", [], description="Paid orders.", notes=layer.semantic_views["paid"].notes)
    catalog = Catalog(tables={}, views={"paid": paid}, layer=layer)
    prompt = render_context(catalog, RetrievedContext(tables=[], views=["paid"], metrics=[], joins=[]))
    assert "  NOTE: Une ligne = une commande payée." in prompt


@pytest.mark.db
def test_vocabulary_screen_saves_a_checked_version(client: TestClient) -> None:
    base = "/api/connections/lumora"
    current = client.get(f"{base}/vocabulary").json()
    assert current["metrics"] and current["semantic_views"] and current["rules"]
    saved = client.put(f"{base}/vocabulary", json={"rules": [*current["rules"], "Une règle ajoutée."]}).json()
    assert saved == {"ok": True, "saved": True, "problems": [], "warnings": []}
    assert client.get(f"{base}/vocabulary").json()["rules"][-1] == "Une règle ajoutée."
    assert client.get(f"{base}/layer/versions").json()["versions"][0]["source"] == "rules"
    # Checked against the database like any change: a join on an unknown column is refused.
    refused = client.put(f"{base}/vocabulary", json={"joins": [["orders.nope", "customers.id"]]}).json()
    assert refused["saved"] is False and refused["problems"]
    assert len(parse_semantic_layer(client.get(f"{base}/layer").json()["yaml"]).metrics) == len(current["metrics"])
