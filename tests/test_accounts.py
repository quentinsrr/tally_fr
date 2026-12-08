"""Accounts of the shared server: passwords, sessions, roles, per-database access and private history."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from tally.agent.store import AuditRecord, SavedQuestion, TurnRecord
from tally.api.app import create_app
from tally.config import Settings
from tally.workspace.accounts import Accounts, hash_password, verify_password
from tally.workspace.appdb import AppDatabase, Connection
from tally.workspace.history import Actor, SqliteStore, acting_as
from tally.workspace.registry import Workspace
from tally.workspace.secrets import SecretBox

from .conftest import LUMORA, make_settings
from .test_api import HERO
from .test_workspace import _pg_form

PASSWORD = "correct-horse-battery"


@pytest.fixture
def appdb(tmp_path: Path) -> AppDatabase:
    db = AppDatabase(tmp_path / "tally.db", SecretBox(Fernet.generate_key()))
    for cid in ("ventes", "rh"):
        db.save(Connection(id=cid, name=cid, dialect="oracle", host="h", port=1521, database="S", username="r",
                           data_schema="A"))  # fmt: skip
    return db


def test_password_hashes_are_salted_and_verified() -> None:
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)
    assert first != second and first.startswith("scrypt$") and PASSWORD not in first
    assert verify_password(PASSWORD, first) and not verify_password("wrong", first)
    assert not verify_password(PASSWORD, "garbage")


def test_accounts_sessions_and_rules(appdb: AppDatabase) -> None:
    accounts = Accounts(appdb)
    assert not accounts.has_admin()
    for bad in ("short", "alice-and-more"):  # too short; contains the user name
        with pytest.raises(ValueError, match="password"):
            accounts.create("alice", bad)
    admin = accounts.create("Admin", PASSWORD, "admin")
    alice = accounts.create("alice", PASSWORD)
    assert admin.username == "admin" and accounts.has_admin() and not alice.is_admin
    with pytest.raises(ValueError, match="already exists"):
        accounts.create("alice", PASSWORD)

    assert accounts.login("alice", "wrong") is None
    logged = accounts.login("ALICE", PASSWORD)
    assert logged is not None
    user, token = logged
    assert accounts.user_for(token) == user and accounts.user_for("forged") is None

    alice = accounts.update(alice.id, connections=["ventes"])
    assert alice.can_use("ventes") and not alice.can_use("rh") and admin.can_use("rh")
    with pytest.raises(ValueError, match="unknown connection"):
        accounts.update(alice.id, connections=["nope"])

    accounts.set_password(alice.id, "another-long-password")  # logs out everywhere
    assert accounts.user_for(token) is None
    logged = accounts.login("alice", "another-long-password")
    assert logged is not None
    accounts.update(alice.id, active=False)  # disabling drops the sessions and refuses logins
    assert accounts.user_for(logged[1]) is None and accounts.login("alice", "another-long-password") is None

    with pytest.raises(ValueError, match="last active administrator"):
        accounts.update(admin.id, role="user")
    with pytest.raises(ValueError, match="last active administrator"):
        accounts.delete(admin.id)
    assert accounts.delete(alice.id) and accounts.get(alice.id) is None


def test_repeated_failures_lock_the_account(appdb: AppDatabase) -> None:
    accounts = Accounts(appdb)
    accounts.create("bob", PASSWORD)
    for _ in range(5):
        assert accounts.login("bob", "wrong", client="10.0.0.1") is None
    with pytest.raises(PermissionError):
        accounts.login("bob", PASSWORD, client="10.0.0.2")  # the right password too, for a while


def test_history_is_private_and_survives_restarts(appdb: AppDatabase) -> None:
    store = SqliteStore(appdb, "ventes")
    with acting_as(Actor("alice")):
        cid = store.new_conversation("CA par mois")
        store.add_turn(TurnRecord(conversation_id=cid, question="CA par mois", status="answered", preview=[[1, 2]]))
        store.audit(AuditRecord(question="CA par mois", status="answered"))
    with acting_as(Actor("bob")):
        assert store.turns(cid) == [] and store.conversations() == [] and not store.owns(cid)
        with pytest.raises(PermissionError):
            store.add_turn(TurnRecord(conversation_id=cid, question="et en 2025 ?", status="answered"))
        store.audit(AuditRecord(question="effectifs", status="answered"))
        assert [r.question for r in store.audit_log()] == ["effectifs"]
    with acting_as(Actor("boss", is_admin=True)):
        assert [r.question for r in store.audit_log()] == ["effectifs", "CA par mois"]
    reopened = SqliteStore(appdb, "ventes")
    with acting_as(Actor("alice")):
        assert [t.question for t in reopened.turns(cid)] == ["CA par mois"]
        assert reopened.turns(cid)[0].preview == [[1, 2]]
        assert [c["title"] for c in reopened.conversations()] == ["CA par mois"]
    assert SqliteStore(appdb, "rh").conversations() == []  # another database, another history
    saved = reopened.add_saved(SavedQuestion("Top 10"))
    assert reopened.add_saved(saved).id == saved.id and [s.question for s in reopened.saved()] == ["Top 10"]
    assert reopened.delete_saved(saved.id) and reopened.saved() == []


# ---- the API ------------------------------------------------------------------------------------------------------
@pytest.fixture
def server(seeded: Settings, tmp_path: Path) -> Iterator[tuple[TestClient, Workspace]]:
    settings = make_settings(instance_dir=tmp_path / "instance", seed_demo=False)
    workspace = Workspace(settings)
    with TestClient(create_app(settings=settings, workspace=workspace)) as client:
        yield client, workspace


def _login(client: TestClient, username: str, password: str = PASSWORD) -> None:
    client.cookies.clear()
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


@pytest.mark.db
def test_api_roles_and_per_database_access(server: tuple[TestClient, Workspace]) -> None:
    client, workspace = server
    first = client.get("/api/auth/me")
    assert first.status_code == 401 and "create the first administrator" in first.json()["detail"]
    workspace.accounts.create("admin", PASSWORD, "admin")
    assert client.get("/api/auth/me").json()["detail"] == "login required"
    assert client.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401

    _login(client, "admin")
    cookie = next(c for c in client.cookies.jar if c.name == "tally_session")
    assert cookie.has_nonstandard_attr("HttpOnly")
    assert client.get("/api/auth/me").json()["role"] == "admin"
    assert client.post("/api/connections", json=_pg_form()).status_code == 201
    assert client.post("/api/connections", json=_pg_form(id="autre", name="Autre")).status_code == 201
    layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
    assert client.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"] is True
    created = client.post("/api/users", json={"username": "alice", "password": PASSWORD, "connections": ["lumora"]})
    assert created.status_code == 201 and created.json()["connections"] == ["lumora"]
    assert client.post("/api/users", json={"username": "bob", "password": "short"}).status_code == 422
    bob = client.post("/api/users", json={"username": "bob", "password": PASSWORD}).json()
    admin_answer = client.post("/api/ask", json={"question": HERO}, params={"connection": "lumora"}).json()
    assert admin_answer["status"] == "answered"

    _login(client, "alice")
    listed = client.get("/api/connections").json()
    assert listed == {"default": "lumora", "connections": [{"id": "lumora", "name": "Lumora (démo)",
                                                            "dialect": "postgres"}]}  # fmt: skip
    for forbidden in (
        client.post("/api/connections", json=_pg_form(id="x")),
        client.put("/api/connections/lumora", json=_pg_form()),
        client.get("/api/connections/lumora/layer"),
        client.get("/api/users"),
        client.get("/health", params={"connection": "autre"}),
    ):
        assert forbidden.status_code == 403
    answer = client.post("/api/ask", json={"question": HERO}).json()
    assert answer["status"] == "answered"
    # Alice cannot continue the administrator's conversation, and sees only her own history.
    follow = client.post(
        "/api/ask", json={"question": "Now by month", "conversation_id": admin_answer["conversation_id"]}
    )
    assert follow.status_code == 404
    assert [c["id"] for c in client.get("/api/conversations").json()] == [answer["conversation_id"]]
    assert [r["question"] for r in client.get("/api/audit").json()] == [HERO]
    assert client.post("/api/auth/password", json={"current": "wrong", "new": "x" * 12}).status_code == 403
    assert (
        client.post("/api/auth/password", json={"current": PASSWORD, "new": "nouveau-mot-de-passe"}).status_code == 204
    )

    _login(client, "bob")
    assert client.get("/health").status_code == 403  # no database open to bob yet
    _login(client, "admin")
    audit = client.get("/api/audit", params={"connection": "lumora"}).json()
    assert {r["username"] for r in audit} == {"admin", "alice"}
    assert client.put(f"/api/users/{bob['id']}", json={"connections": ["autre"]}).json()["connections"] == ["autre"]
    me = client.get("/api/auth/me").json()
    assert client.delete(f"/api/users/{me['id']}").status_code == 422
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
