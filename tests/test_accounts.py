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
    with pytest.raises(PermissionError, match="15 minutes"):
        accounts.login("bob", PASSWORD, client="10.0.0.1")  # the right password too, for a while
    # Wrong passwords typed on another computer do not lock the owner out (as in MedFlow).
    assert accounts.login("bob", PASSWORD, client="10.0.0.2") is not None
    accounts.reset_password(accounts.users()[0].id)  # an administrator's reset unlocks the name
    assert accounts.login("bob", "wrong", client="10.0.0.1") is None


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


def _first_login(client: TestClient, username: str, provisional: str) -> None:
    """A provisional password allows nothing but choosing one's own password."""
    _login(client, username, provisional)
    assert client.get("/api/auth/me").json()["must_change"] is True
    assert client.get("/api/connections").status_code == 403
    assert client.post("/api/auth/password", json={"current": provisional, "new": PASSWORD}).status_code == 204
    _login(client, username)
    assert client.get("/api/auth/me").json()["must_change"] is False


def _login(client: TestClient, username: str, password: str = PASSWORD) -> None:
    client.cookies.clear()
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


@pytest.mark.db
def test_api_roles_and_per_database_access(server: tuple[TestClient, Workspace]) -> None:
    client, workspace = server
    # A new install has admin / admin, to be changed at the first login (as in MedFlow).
    assert client.get("/api/auth/me").json()["detail"] == "login required"
    assert client.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
    _login(client, "admin", "admin")
    assert client.post("/api/auth/password", json={"current": "admin", "new": "admin"}).status_code == 422
    _first_login(client, "admin", "admin")
    assert not workspace.accounts.ensure_admin()  # there is an administrator now: nothing reset
    cookie = next(c for c in client.cookies.jar if c.name == "tally_session")
    assert cookie.has_nonstandard_attr("HttpOnly")
    assert client.get("/api/auth/me").json()["role"] == "admin"
    assert client.post("/api/connections", json=_pg_form()).status_code == 201
    assert client.post("/api/connections", json=_pg_form(id="autre", name="Autre")).status_code == 201
    layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
    assert client.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"] is True
    created = client.post("/api/users", json={"username": "alice", "connections": ["lumora"]})
    assert created.status_code == 201 and created.json()["connections"] == ["lumora"]
    alice_provisional = created.json()["provisional_password"]
    assert len(alice_provisional) >= 12 and created.json()["must_change"] is True
    assert client.post("/api/users", json={"username": "alice"}).status_code == 422
    bob = client.post("/api/users", json={"username": "bob"}).json()
    admin_answer = client.post("/api/ask", json={"question": HERO}, params={"connection": "lumora"}).json()
    assert admin_answer["status"] == "answered"

    _first_login(client, "alice", alice_provisional)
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

    _first_login(client, "bob", bob["provisional_password"])
    assert client.get("/health").status_code == 403  # no database open to bob yet
    _login(client, "admin")
    reset = client.put(f"/api/users/{bob['id']}", json={"reset_password": True}).json()
    assert reset["must_change"] is True and reset["provisional_password"] != bob["provisional_password"]
    audit = client.get("/api/audit", params={"connection": "lumora"}).json()
    assert {r["username"] for r in audit} == {"admin", "alice"}
    assert client.put(f"/api/users/{bob['id']}", json={"connections": ["autre"]}).json()["connections"] == ["autre"]
    me = client.get("/api/auth/me").json()
    assert client.delete(f"/api/users/{me['id']}").status_code == 422
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_initial_admin_provisional_passwords_and_rules(appdb: AppDatabase) -> None:
    accounts = Accounts(appdb)
    assert accounts.ensure_admin() and not accounts.ensure_admin()
    admin = accounts.users()[0]
    assert (admin.username, admin.role, admin.must_change) == ("admin", "admin", True)
    assert accounts.login("admin", "admin") is not None
    for bad, reason in (("court", "12"), ("aaaaaaaaaaaaaaa", "repetitive"), ("mon-admin-2026!", "user name")):
        with pytest.raises(ValueError, match=reason):
            accounts.set_password(admin.id, bad)
    with pytest.raises(ValueError, match="password"):
        accounts.set_password(admin.id, "admin")
    accounts.set_password(admin.id, PASSWORD)
    with pytest.raises(ValueError, match="differ"):
        accounts.set_password(admin.id, PASSWORD)
    assert not accounts.get(admin.id).must_change  # type: ignore[union-attr]

    alice, provisional = accounts.invite("alice")
    assert alice.must_change and accounts.login("alice", provisional) is not None
    second = accounts.reset_password(alice.id)
    assert second != provisional and accounts.login("alice", provisional) is None

    # Locked out: reset-admin puts admin / admin back, as an administrator, active.
    accounts.update(alice.id, role="admin")
    accounts.update(admin.id, active=False, role="user")
    accounts.reset_admin()
    again = accounts.get(admin.id)
    assert again is not None and again.is_admin and again.active and again.must_change
    assert accounts.login("admin", "admin") is not None


def test_history_list_rename_delete_and_generated_title(appdb: AppDatabase) -> None:
    from types import SimpleNamespace

    from tally.agent.loop import Agent, AgentResult
    from tally.llm.base import Completion

    store = SqliteStore(appdb, "ventes")
    with acting_as(Actor("alice")):
        old = store.new_conversation()
        store.add_turn(TurnRecord(conversation_id=old, question="CA par mois", status="answered",
                                  display={"rows": [[1]], "chart": {"type": "kpi"}}))  # fmt: skip
        empty = store.new_conversation()  # nothing asked yet: not listed
        new = store.new_conversation()
        store.add_turn(TurnRecord(conversation_id=new, question="Top clients", status="answered"))
        assert [c["id"] for c in store.conversations()] == [new, old] and empty not in str(store.conversations())
        assert store.turns(old)[0].display["chart"] == {"type": "kpi"}
        assert store.rename(old, "  Chiffre   mensuel ") and store.conversations()[1]["title"] == "Chiffre mensuel"
    with acting_as(Actor("bob")):
        assert not store.rename(old, "pris") and not store.delete_conversation(old)
    with acting_as(Actor("alice")):
        assert store.delete_conversation(new) and [c["id"] for c in store.conversations()] == [old]

        # The model names a conversation in the background; a bad reply keeps the question as the title.
        def model(text: str) -> SimpleNamespace:
            return SimpleNamespace(complete=lambda *a, **k: Completion(text=text, model="m"))

        agent = SimpleNamespace(
            _language=lambda: "fr", answer_llm=None, store=store, llm=model(' "Ventes mensuelles." ')
        )
        Agent._name_conversation(agent, AgentResult(conversation_id=old, question="CA par mois"))  # type: ignore[arg-type]
        assert store.conversations()[0]["title"] == "Ventes mensuelles"
        for bad in ("Titre\nAvec une seconde ligne", '{"action": "refuse"}'):
            agent.llm = model(bad)
            Agent._name_conversation(agent, AgentResult(conversation_id=old, question="CA par mois"))  # type: ignore[arg-type]
            assert store.conversations()[0]["title"] == "Ventes mensuelles"


def test_users_rate_their_own_answers_and_admins_see_the_wrong_ones(appdb: AppDatabase) -> None:
    store = SqliteStore(appdb, "ventes")
    with acting_as(Actor("ana")):
        cid = store.new_conversation()
        turn = TurnRecord(conversation_id=cid, question="CA par mois", status="answered", sql="SELECT 1", answer="12")
        store.add_turn(turn)
        assert store.rate(turn.id, -1, " il manque mars ")
        assert store.ratings(cid) == {turn.id: {"rating": -1, "comment": "il manque mars"}}
    with acting_as(Actor("bob")):
        assert not store.rate(turn.id, 1)  # not his answer
        assert store.ratings(cid) == {}
    reported = SqliteStore(appdb, "ventes").reported()
    assert [(r["username"], r["question"], r["sql"], r["comment"]) for r in reported] == [
        ("ana", "CA par mois", "SELECT 1", "il manque mars")
    ]
    assert SqliteStore(appdb, "rh").reported() == []
    with acting_as(Actor("ana")):
        assert store.rate(turn.id, 1) and store.reported() == []  # changed her mind: right after all
        assert store.rate(turn.id, -1)
    assert store.dismiss(turn.id) and store.reported() == [] and not store.dismiss(turn.id)
    with acting_as(Actor("ana")):
        store.rate(turn.id, -1)
        assert store.delete_conversation(cid)
    assert store.reported() == []  # gone with the conversation


def test_monitoring_counts_questions_times_and_ratings_by_day(appdb: AppDatabase) -> None:
    import datetime as dt

    from tally.workspace.monitoring import summary

    store = SqliteStore(appdb, "ventes")
    day = dt.datetime(2026, 12, 10, 9, tzinfo=dt.UTC)
    with acting_as(Actor("ana")):
        for status, ms in (("answered", 1000), ("answered", 3000), ("answered", 9000), ("refused", 0), ("error", 0)):
            store.audit(AuditRecord(question=f"q{ms}", status=status, duration_ms=ms, ts=day))
        cid = store.new_conversation()
        turn = TurnRecord(conversation_id=cid, question="q", status="answered")
        store.add_turn(turn)
        store.rate(turn.id, -1)
    with acting_as(Actor("bob")):
        store.audit(AuditRecord(question="old", status="answered", duration_ms=50, ts=day - dt.timedelta(days=30)))
    report = summary(appdb, days=3, today=dt.date(2026, 12, 11))
    assert [d["day"] for d in report["days"]] == ["2026-12-09", "2026-12-10", "2026-12-11"]
    t = report["totals"]
    assert (t["questions"], t["answered"], t["refused"], t["errors"], t["users"]) == (5, 3, 1, 1, 1)
    assert (t["p50_ms"], t["p95_ms"]) == (3000, 9000)
    assert report["days"][1]["questions"] == 5 and report["days"][0]["questions"] == 0
    assert report["connections"][0]["id"] == "ventes"
    assert [s["question"] for s in report["slowest"]] == ["q9000", "q3000", "q1000"]
    assert t["thumbs_down"] == 0  # rated today, outside the span
    assert summary(appdb, days=1)["totals"]["thumbs_down"] == 1
