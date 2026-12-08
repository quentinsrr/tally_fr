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


@pytest.fixture
def client(seeded: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(instance_dir=tmp_path / "instance", seed_demo=False)
    workspace = Workspace(settings)
    workspace.accounts.create("admin", "un-mot-de-passe-long", "admin")
    with TestClient(create_app(settings=settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "un-mot-de-passe-long"})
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
    assert saved == {"ok": True, "saved": True, "problems": []}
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
