"""Settings changed from the web UI (saved in the application database, over .env) and backups."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.workspace.backup import check_backup, create_backup, list_backups, restore_backup
from tally.workspace.registry import Workspace

from .conftest import make_settings


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False, max_rows=1000))


@pytest.fixture
def admin(workspace: Workspace) -> Iterator[TestClient]:
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    workspace.accounts.create("bob", "un-autre-mot-de-passe", "user")
    with TestClient(create_app(settings=workspace.settings, workspace=workspace)) as client:
        assert client.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"}).is_success
        yield client


def test_overrides_are_saved_applied_and_reset(admin: TestClient, workspace: Workspace, tmp_path: Path) -> None:
    state = admin.get("/api/settings").json()
    assert state["values"]["max_rows"] == 1000 and state["overridden"] == []
    assert state["server"]["cookie_secure"] is False and state["backups"] == []

    changed = admin.put("/api/settings", json={"changes": {"max_rows": 200, "session_hours": 2}})
    assert changed.status_code == 200 and changed.json()["values"]["max_rows"] == 200
    assert changed.json()["defaults"]["max_rows"] == 1000 and changed.json()["overridden"] == [
        "max_rows",
        "session_hours",
    ]
    assert workspace.settings.max_rows == 200 and workspace.accounts.session_hours == 2
    # Kept across restarts: a new Workspace on the same instance reads them back.
    again = Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False, max_rows=1000))
    assert again.settings.max_rows == 200

    for bad in ({"max_rows": 0}, {"session_hours": 10_000}, {"llm_provider": "openai"}, {"clarify_policy": "never"}):
        refused = admin.put("/api/settings", json={"changes": bad})
        assert refused.status_code == 422, bad
    assert workspace.settings.max_rows == 200  # nothing changed by a refused request

    reset = admin.put("/api/settings", json={"changes": {"max_rows": None}}).json()
    assert reset["values"]["max_rows"] == 1000 and reset["overridden"] == ["session_hours"]


def test_settings_are_for_administrators_only(admin: TestClient) -> None:
    admin.post("/api/auth/logout")
    assert admin.get("/api/settings").status_code == 401
    admin.post("/api/auth/login", json={"username": "bob", "password": "un-autre-mot-de-passe"})
    assert admin.get("/api/settings").status_code == 403
    assert admin.put("/api/settings", json={"changes": {"max_rows": 5}}).status_code == 403
    assert admin.post("/api/settings/backups").status_code == 403


def test_backup_from_the_api(admin: TestClient, workspace: Workspace) -> None:
    created = admin.post("/api/settings/backups")
    assert created.status_code == 201 and created.json()["backups"][0]["name"] == created.json()["name"]
    path = workspace.settings.instance_dir / "backups" / created.json()["name"]
    assert path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone() == (3,)  # with the initial admin


def test_backups_rotate_and_restore_keeps_a_safety_copy(workspace: Workspace, tmp_path: Path) -> None:
    database, directory = workspace.appdb.path, tmp_path / "backups"
    workspace.accounts.create("before", "un-mot-de-passe-long", "user")
    first = create_backup(database, directory)
    for _ in range(4):
        create_backup(database, directory, keep=3)
    assert len(list_backups(directory)) == 3 and not first.exists()  # the oldest went

    kept = Path(directory / list_backups(directory)[0]["name"])
    workspace.accounts.create("after", "un-mot-de-passe-long", "user")
    safety = restore_backup(kept, database, directory)
    assert safety is not None and safety.exists()
    names = {u.username for u in Workspace(workspace.base_settings).accounts.users()}
    assert names == {"admin", "before"}
    with sqlite3.connect(safety) as conn:  # what was replaced can still be put back
        assert {r[0] for r in conn.execute("SELECT username FROM users")} == {"admin", "before", "after"}

    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all")
    with pytest.raises(ValueError, match="not a Tally database"):
        check_backup(junk)
    with pytest.raises(ValueError, match="no such file"):
        restore_backup(tmp_path / "missing.db", database, directory)
