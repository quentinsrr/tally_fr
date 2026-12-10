"""Test questions and evaluation runs managed from the web UI (offline model on the Lumora demo)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.config import Settings
from tally.workspace.registry import Workspace

from .conftest import LUMORA, make_settings
from .test_workspace import _pg_form

ITEMS = [
    {"id": "produits", "category": "lookup", "question": "How many products are in the catalog?",
     "gold_sql": "SELECT count(*) AS products FROM products"},
    # The offline model answers with the demo's SQL (APAC countries): this expected SQL differs on purpose.
    {"id": "asie", "category": "lookup", "question": "Which countries do we sell to in Asia Pacific?",
     "gold_sql": "SELECT name FROM countries"},
]  # fmt: skip


@pytest.fixture
def client(seeded: Settings, tmp_path: Path) -> Iterator[TestClient]:
    workspace = Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False))
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    workspace.accounts.create("bob", "un-autre-mot-de-passe", "user")
    with TestClient(create_app(settings=workspace.settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"})
        assert c.post("/api/connections", json=_pg_form()).status_code == 201
        layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
        assert c.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"]
        yield c


def _wait(client: TestClient, run_id: int, seconds: float = 60) -> dict:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        run = client.get(f"/api/connections/lumora/eval/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.2)
    raise TimeoutError(run_id)


@pytest.mark.db
def test_questions_are_checked_saved_and_scored(client: TestClient) -> None:
    base = "/api/connections/lumora/eval"
    assert client.get(f"{base}/items").json() == {"items": []}
    assert client.post(f"{base}/runs").status_code == 409  # nothing to run yet

    for bad in (
        [{"id": "x", "category": "c", "question": "q"}],  # an answer needs its expected SQL
        [ITEMS[0], ITEMS[0]],
    ):  # duplicate id
        assert client.put(f"{base}/items", json={"items": bad}).status_code == 422
    assert client.put(f"{base}/items", json={"items": ITEMS}).status_code == 200
    assert [i["id"] for i in client.get(f"{base}/items").json()["items"]] == ["produits", "asie"]

    good = client.post(f"{base}/check", json={"gold_sql": "SELECT count(*) AS n FROM products"}).json()
    assert good["ok"] and good["row_count"] == 1
    broken = client.post(f"{base}/check", json={"gold_sql": "SELECT nope FROM products"}).json()
    assert broken["ok"] is False and "nope" in broken["error"]

    run_id = client.post(f"{base}/runs").json()["id"]
    run = _wait(client, run_id)
    assert run["status"] == "done" and run["done"] == 2 and run["model"]
    correct = {item["id"]: item["correct"] for item in run["items"]}
    assert correct == {"produits": True, "asie": False}
    assert run["summary"]["execution_accuracy"]["correct"] == 1 and run["summary"]["passed"] == {"count": 1, "total": 2}
    listed = client.get(f"{base}/runs").json()["runs"]
    assert listed[0]["id"] == run_id and listed[0]["done"] == 2 and "items" not in listed[0]
    # The run used its own agent: nothing in the administrator's history or audit log.
    assert client.get("/api/conversations", params={"connection": "lumora"}).json() == []
    assert client.get("/api/audit", params={"connection": "lumora"}).json() == []

    # A wrong expected SQL stops the run with the question named.
    client.put(f"{base}/items", json={"items": [{**ITEMS[0], "gold_sql": "SELECT nope FROM products"}]})
    failed = _wait(client, client.post(f"{base}/runs").json()["id"])
    assert failed["status"] == "failed" and failed["error"].startswith("produits:")

    imported = client.post(
        f"{base}/import", json={"yaml": "- id: a\n  category: c\n  question: q\n  gold_sql: SELECT 1\n"}
    )
    assert imported.json()["items"][0]["id"] == "a"
    assert client.post(f"{base}/import", json={"yaml": "- id: a\n"}).status_code == 422

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "bob", "password": "un-autre-mot-de-passe"})
    assert client.get(f"{base}/items").status_code == 403
    assert client.post(f"{base}/runs").status_code == 403


def test_a_run_left_running_is_marked_interrupted(tmp_path: Path) -> None:
    from tally.workspace.appdb import Connection

    settings = make_settings(instance_dir=tmp_path / "instance", seed_demo=False)
    workspace = Workspace(settings)
    workspace.appdb.save(Connection(id="b", name="B", dialect="postgres", host="h", port=5432, database="d",
                                    username="u", data_schema="public"))  # fmt: skip
    with workspace.appdb.connect() as conn:
        conn.execute("INSERT INTO eval_runs (connection_id, status, started_at, total) VALUES ('b', 'running', 'x', 3)")
    # A CLI command (tally.sh etat, backups...) builds a Workspace while the server runs: the run stays running.
    assert Workspace(settings).evaluations.runs("b")[0]["status"] == "running"
    with TestClient(create_app(settings=settings)):  # server start
        pass
    assert Workspace(settings).evaluations.runs("b")[0]["status"] == "interrupted"


@pytest.mark.db
def test_no_evaluation_on_a_database_that_may_not_run_queries(client: TestClient) -> None:
    base = "/api/connections/lumora/eval"
    client.put(f"{base}/items", json={"items": ITEMS})
    form = {**_pg_form(), "data_access": ["allow_explain"]}
    assert client.put("/api/connections/lumora", json=form).status_code == 200
    started = client.post(f"{base}/runs")
    assert started.status_code == 409 and "Exécuter les requêtes" in started.json()["detail"]
    checked = client.post(f"{base}/check", json={"gold_sql": "SELECT count(*) FROM products"}).json()
    assert checked["ok"] is False and "Exécuter les requêtes" in checked["error"]
