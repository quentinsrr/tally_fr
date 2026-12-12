import asyncio
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tally.api.app import create_app
from tally.api.runs import Runs
from tally.config import Settings
from tally.llm.gpu_queue import Cancelled, GpuQueue, stoppable
from tally.workspace.appdb import AppDatabase, SecretBox
from tally.workspace.registry import Workspace

from .conftest import LUMORA, make_settings
from .test_api import HERO
from .test_workspace import _pg_form


def test_follow_replays_then_waits_for_the_end() -> None:
    runs = Runs()
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    runs.emit(run, "step", {"n": 1})

    async def collect() -> list[str]:
        async def finish() -> None:
            await asyncio.sleep(0.05)
            runs.emit(run, "step", {"n": 2})
            runs.emit(run, "done", {"ok": True})

        task = asyncio.create_task(finish())
        seen = [event async for event, _ in runs.follow(run, poll=0.01)]
        await task
        return seen

    assert asyncio.run(collect()) == ["step", "step", "done"]
    assert run.done and runs.get(run.id, "ana") is run


def test_runs_are_private_to_their_owner() -> None:
    runs = Runs()
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    assert runs.get(run.id, "bob") is None
    assert runs.mine("bob") == [] and [r["id"] for r in runs.mine("ana")] == [run.id]


def test_the_journal_keeps_a_question_until_it_ends(tmp_path: Path) -> None:
    appdb = AppDatabase(tmp_path / "tally.db", SecretBox.from_settings("", tmp_path / "secret.key"))
    runs = Runs(appdb)
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None,
                     request={"question": "q"})  # fmt: skip
    assert [r["id"] for r in Runs(appdb).leftovers()] == [run.id]  # what a restarted server would find
    runs.emit(run, "done", {})
    assert Runs(appdb).leftovers() == []


@pytest.mark.db
def test_a_question_cut_by_a_restart_is_asked_again_at_the_next_start(seeded: Settings, tmp_path: Path) -> None:
    workspace = Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False))
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    with TestClient(create_app(settings=workspace.settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"})
        assert c.post("/api/connections", json=_pg_form()).status_code == 201
        layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
        assert c.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"]
    # The server stopped while this question ran: it is still written down.
    request = {"question": HERO, "thread": "tab-1"}
    Runs(workspace.appdb).start(
        owner="chef",
        connection="lumora",
        thread="tab-1",
        question=HERO,
        conversation_id=None,
        request=request,
        run_id="cut",
    )
    with TestClient(create_app(settings=workspace.settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"})
        assert [r["id"] for r in c.get("/api/runs").json()] == ["cut"]
        events = c.get("/api/runs/cut/stream").text
        assert "event: done" in events and '"status": "answered"' in events
    assert Runs(workspace.appdb).leftovers() == []


def test_running_counts_only_the_owners_unfinished_questions() -> None:
    runs = Runs()
    first = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    runs.start(owner="bob", connection="c", thread="t", question="q", conversation_id=None)
    runs.emit(first, "done", {})
    assert runs.running("ana") == 1 and runs.running("bob") == 1


def test_a_stopped_question_ends_at_its_next_step_and_is_not_asked_again(tmp_path: Path) -> None:
    appdb = AppDatabase(tmp_path / "tally.db", SecretBox.from_settings("", tmp_path / "secret.key"))
    runs = Runs(appdb)
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None, request={})
    assert not runs.cancel(run.id, "bob")  # someone else's
    assert runs.cancel(run.id, "ana") and runs.mine("ana")[0]["stopping"]
    assert Runs(appdb).leftovers() == []
    with pytest.raises(Cancelled):
        runs.emit(run, "step", {"n": 1})
    runs.emit(run, "error", {"error": "cancelled"})
    assert run.done and not runs.cancel(run.id, "ana")


def test_a_stopped_question_leaves_the_model_queue() -> None:
    queue = GpuQueue(slots=1)
    stop = threading.Event()
    with queue.slot("m", ["h"]):
        outcome: list[str] = []

        def wait() -> None:
            try:
                with stoppable(stop), queue.slot("m", ["h"]):
                    outcome.append("ran")
            except Cancelled:
                outcome.append("cancelled")

        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.1)
        stop.set()
        waiter.join(timeout=3)
        assert outcome == ["cancelled"]
    assert queue.state()["waiting"] == []


@pytest.mark.db
def test_the_asker_stops_a_question_through_the_api(seeded: Settings, tmp_path: Path) -> None:
    workspace = Workspace(make_settings(instance_dir=tmp_path / "instance", seed_demo=False, fake_delay_seconds=2))
    workspace.accounts.create("chef", "un-mot-de-passe-long", "admin")
    with TestClient(create_app(settings=workspace.settings, workspace=workspace)) as c:
        c.post("/api/auth/login", json={"username": "chef", "password": "un-mot-de-passe-long"})
        assert c.post("/api/connections", json=_pg_form()).status_code == 201
        layer = (LUMORA / "semantic_layer.yaml").read_text(encoding="utf-8")
        assert c.put("/api/connections/lumora/layer", json={"yaml": layer}).json()["saved"]
        asker = threading.Thread(
            target=c.post, args=("/api/ask/stream?connection=lumora",), kwargs={"json": {"question": HERO}}
        )
        asker.start()
        while not (listed := c.get("/api/runs").json()):
            time.sleep(0.05)
        run_id = listed[0]["id"]
        assert c.post(f"/api/runs/{run_id}/cancel").json() == {"stopping": True}
        events = c.get(f"/api/runs/{run_id}/stream").text
        assert '"error": "cancelled"' in events and "event: done" not in events
        assert c.post(f"/api/runs/{run_id}/cancel").status_code == 404
        asker.join(timeout=10)
