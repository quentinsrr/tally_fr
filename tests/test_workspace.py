"""Several databases in one Tally: encrypted passwords, the application database, the connections API."""

from __future__ import annotations

import sqlite3
import stat
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.config import Settings
from tally.workspace.appdb import AppDatabase, Connection
from tally.workspace.registry import Workspace, connection_from_settings
from tally.workspace.secrets import SecretBox

from .conftest import LUMORA, TEST_DATABASE_URL, make_settings
from .test_api import HERO


def _connection(**overrides: object) -> Connection:
    data: dict[str, object] = {
        "id": "ventes",
        "name": "Ventes",
        "dialect": "oracle",
        "host": "db.example",
        "port": 1521,
        "database": "PROD",
        "username": "tally_reader",
        "password": "p@ss/word:1",
        "data_schema": "APP",
    }
    data.update(overrides)
    return Connection(**data)  # type: ignore[arg-type]


def test_secret_box_round_trip_and_key_file(tmp_path: Path) -> None:
    key_file = tmp_path / "instance" / "secret.key"
    box = SecretBox.from_settings("", key_file)
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    db = AppDatabase(tmp_path / "instance" / "tally.db", box)
    assert stat.S_IMODE(db.path.stat().st_mode) == 0o600
    token = box.encrypt("s3cret")
    assert token != "s3cret" and box.decrypt(token) == "s3cret"
    assert SecretBox.from_settings("", key_file).decrypt(token) == "s3cret"  # same key file, same key
    with pytest.raises(ValueError, match="secret key changed"):
        SecretBox(Fernet.generate_key()).decrypt(token)
    assert box.encrypt("") == "" and box.decrypt("") == ""


def test_app_database_keeps_passwords_encrypted(tmp_path: Path) -> None:
    db = AppDatabase(tmp_path / "tally.db", SecretBox(Fernet.generate_key()))
    db.save(_connection())
    raw = sqlite3.connect(tmp_path / "tally.db").execute("SELECT password_enc FROM connections").fetchone()[0]
    assert "p@ss" not in raw
    loaded = db.get("ventes")
    assert loaded is not None and loaded.password == "p@ss/word:1"
    assert "password" not in loaded.public() and loaded.public()["has_password"] is True
    # An update without a password keeps the stored one; with one, replaces it.
    db.save(_connection(name="Ventes 2", password=""), keep_password=True)
    assert (got := db.get("ventes")) is not None and got.password == "p@ss/word:1" and got.name == "Ventes 2"
    db.save(_connection(password="new"), keep_password=True)
    assert (got := db.get("ventes")) is not None and got.password == "new"
    assert [c.id for c in db.connections()] == ["ventes"]
    assert db.delete("ventes") and db.get("ventes") is None and not db.delete("ventes")


def test_connection_url_quotes_credentials_and_fields_are_checked() -> None:
    url = urlsplit(_connection().url())
    assert url.scheme == "oracle" and url.hostname == "db.example" and url.port == 1521 and url.path == "/PROD"
    assert url.password == "p%40ss%2Fword%3A1"
    assert _connection(dialect="postgres", port=5432).url().startswith("postgresql://")
    for bad in ({"id": "Ventes !"}, {"dialect": "mysql"}, {"host": " "}, {"port": 0}):
        with pytest.raises(ValueError):
            _connection(**bad).check()


def test_import_of_the_env_database() -> None:
    settings = make_settings(db_dialect="oracle", reader_database_url="oracle://r%40d:pw@h:1522/SVC", data_schema="S")
    connection = connection_from_settings(settings, "banc", "Banc")
    assert (connection.host, connection.port, connection.database) == ("h", 1522, "SVC")
    assert (connection.username, connection.password, connection.data_schema) == ("r@d", "pw", "S")


# ---- the API, against the PostgreSQL test database ---------------------------------------------------------------
def _pg_form(**overrides: object) -> dict[str, object]:
    target = urlsplit(TEST_DATABASE_URL or "postgresql://tally:tally@localhost:5432/tally_test")
    form: dict[str, object] = {
        "id": "lumora",
        "name": "Lumora (démo)",
        "dialect": "postgres",
        "host": target.hostname,
        "port": target.port,
        "database": target.path.strip("/"),
        "username": "tally_reader",
        "password": "tally_reader",
        "data_schema": "public",
    }
    form.update(overrides)
    return form


@pytest.fixture
def client(seeded: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(instance_dir=tmp_path / "instance", seed_demo=False)
    workspace = Workspace(settings)
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    with TestClient(create_app(settings=settings, workspace=workspace)) as c:
        assert c.get("/api/connections").status_code == 401
        assert c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"}).is_success
        yield c


@pytest.mark.db
def test_connections_api_from_creation_to_a_question(client: TestClient) -> None:
    assert client.get("/api/connections").json() == {"default": None, "connections": []}
    assert client.get("/health").status_code == 503  # nothing configured yet

    bad = client.post("/api/connections/test", json=_pg_form(password="wrong")).json()
    assert bad["ok"] is False and "wrong" not in bad["error"]
    good = client.post("/api/connections/test", json=_pg_form()).json()
    assert good["ok"] is True and "orders" in good["tables"]
    assert good["write_rights"] == [] and good["warnings"] == []  # the demo's reader can only SELECT
    owner = urlsplit(TEST_DATABASE_URL or "postgresql://tally:tally@localhost:5432/tally_test")
    risky = client.post("/api/connections/test", json=_pg_form(username=owner.username, password=owner.password)).json()
    assert risky["ok"] is True and "superuser" in risky["write_rights"]
    assert "peut modifier la base" in risky["warnings"][0] and "DELETE sur" in risky["warnings"][0]
    empty = client.post("/api/connections/test", json=_pg_form(data_schema="tally")).json()  # Tally's own schema
    assert empty["ok"] is True and any("aucune table visible" in w for w in empty["warnings"])
    missing = client.post("/api/connections/test", json=_pg_form(data_schema="nope")).json()
    assert missing["ok"] is False and "nope" in missing["error"]

    created = client.post("/api/connections", json=_pg_form())
    assert created.status_code == 201 and "password" not in created.json()
    assert client.post("/api/connections", json=_pg_form()).status_code == 409
    listed = client.get("/api/connections").json()
    assert listed["default"] == "lumora" and listed["connections"][0]["has_password"] is True

    # The semantic layer is checked against the database before it is saved.
    layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
    broken = client.put(
        "/api/connections/lumora/layer", json={"yaml": layer + "\njoins: [[orders.nope, customers.id]]\n"}
    )
    assert broken.json()["saved"] is False and any("orders.nope" in p for p in broken.json()["problems"])
    assert client.put("/api/connections/lumora/layer", json={"yaml": "tables: [1, 2"}).json()["saved"] is False
    saved = client.put("/api/connections/lumora/layer", json={"yaml": layer}).json()
    assert saved == {"ok": True, "saved": True, "problems": [], "warnings": []}
    assert client.get("/api/connections/lumora/layer").json()["yaml"] == layer

    health = client.get("/health", params={"connection": "lumora"}).json()
    assert health["company"] and health["tables"] > 5
    answer = client.post("/api/ask", json={"question": HERO}, headers={"X-Tally-Connection": "lumora"}).json()
    assert answer["status"] == "answered" and answer["row_count"] == 5

    # An update without a password keeps it; the agent is rebuilt with the new settings.
    renamed = client.put("/api/connections/lumora", json=_pg_form(name="Lumora", password=""))
    assert renamed.status_code == 200 and renamed.json()["name"] == "Lumora"
    assert client.get("/health").json()["tables"] > 5
    assert client.get("/health", params={"connection": "nope"}).status_code == 404
    assert client.delete("/api/connections/lumora").status_code == 204
    assert client.get("/api/connections").json()["connections"] == []


def test_updating_a_connection_keeps_user_access_and_layer_versions(tmp_path: Path) -> None:
    """INSERT OR REPLACE would delete the row first, and with it (ON DELETE CASCADE) who may use it."""
    from tally.workspace.accounts import Accounts

    appdb = AppDatabase(tmp_path / "tally.db", SecretBox(Fernet.generate_key().decode()))
    connection = appdb.save(_connection(dialect="postgres", data_schema="public"))
    accounts = Accounts(appdb)
    user = accounts.create("bob", "un-mot-de-passe-long", "user")
    accounts.update(user.id, connections=["ventes"])
    appdb.add_layer_version("ventes", "version: 1\n", author="admin", source="editor")
    connection.name = "Ventes (prod)"
    appdb.save(connection, keep_password=True)
    assert accounts.get(user.id).connections == ["ventes"]  # type: ignore[union-attr]
    assert len(appdb.layer_versions("ventes")) == 1
    appdb.delete("ventes")
    assert appdb.layer_versions("ventes") == [] and accounts.get(user.id).connections == []  # type: ignore[union-attr]


def test_data_access_is_stored_and_reaches_the_settings(tmp_path: Path) -> None:
    from tally.config import Settings
    from tally.workspace.registry import connection_settings

    db = AppDatabase(tmp_path / "tally.db", SecretBox(Fernet.generate_key()))
    db.save(_connection())
    got = db.get("ventes")
    assert got is not None and len(got.data_access) == 4  # everything allowed by default
    got.data_access = ["allow_explain"]
    db.save(got)
    got = db.get("ventes")
    assert got is not None and got.data_access == ["allow_explain"]
    settings = connection_settings(Settings(), got)
    assert settings.allow_explain and not settings.allow_execute and not settings.show_rows
    assert not settings.send_rows_to_model
