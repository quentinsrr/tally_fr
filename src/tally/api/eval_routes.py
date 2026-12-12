"""Test questions of a database and their evaluation runs (administrators)."""

from __future__ import annotations

from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import ValidationError

from tally.api.auth import Admin
from tally.eval.benchmark import BenchmarkItem, check_items
from tally.eval.runner import gold_cache
from tally.workspace.evaluations import eval_services
from tally.workspace.history import SqliteStore
from tally.workspace.registry import Workspace


def _workspace(request: Request, connection_id: str) -> Workspace:
    workspace: Workspace | None = request.app.state.workspace
    if workspace is None:
        raise HTTPException(503, "the application database is not enabled")
    if workspace.appdb.get(connection_id) is None:
        raise HTTPException(404, f"unknown connection {connection_id!r}")
    return workspace


NO_EXECUTE = (
    "running queries is turned off for this database (Bases de données, « Exécuter les requêtes »): an evaluation "
    "runs the expected SQL and the model's SQL to compare their results"
)


def _executes(workspace: Workspace, connection_id: str) -> bool:
    """Whether the database allows running queries: without it an evaluation can compare nothing."""
    connection = workspace.appdb.get(connection_id)
    return connection is not None and "allow_execute" in connection.data_access


def _problem(exc: Exception) -> HTTPException:
    if isinstance(exc, ValidationError):
        error = exc.errors()[0]
        where = ".".join(str(p) for p in error["loc"])
        return HTTPException(422, f"{where}: {error['msg']}" if where else error["msg"])
    return HTTPException(422, str(exc).splitlines()[0][:300])


def eval_routes() -> APIRouter:
    """Build the routes of the per-database evaluation screen.

    Returns:
        The router.
    """
    router = APIRouter(prefix="/api/connections/{connection_id}/eval", tags=["evaluation"])

    @router.get("/reported")
    def reported(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        """Answers the users rated wrong (👎), to turn into test questions."""
        workspace = _workspace(request, connection_id)
        return {"reported": SqliteStore(workspace.appdb, connection_id).reported()}

    @router.delete("/reported/{turn_id}", status_code=204)
    def dismiss(request: Request, admin: Admin, connection_id: str, turn_id: str) -> None:
        workspace = _workspace(request, connection_id)
        if not SqliteStore(workspace.appdb, connection_id).dismiss(turn_id):
            raise HTTPException(404, "not in the list")

    @router.get("/items")
    def get_items(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        items = _workspace(request, connection_id).evaluations.items(connection_id)
        return {"items": [i.model_dump(exclude_defaults=True) for i in items]}

    @router.put("/items")
    def put_items(
        request: Request, admin: Admin, connection_id: str, items: Annotated[list[dict[str, Any]], Body(embed=True)]
    ) -> dict[str, Any]:
        workspace = _workspace(request, connection_id)
        try:
            saved = workspace.evaluations.save_items(connection_id, items, author=admin.username if admin else "")
        except (ValidationError, ValueError) as exc:
            raise _problem(exc) from exc
        return {"items": [i.model_dump(exclude_defaults=True) for i in saved]}

    @router.post("/import")
    def import_items(
        request: Request, admin: Admin, connection_id: str,
        yaml_text: Annotated[str, Body(embed=True, alias="yaml", max_length=2_000_000)],
    ) -> dict[str, Any]:  # fmt: skip
        """Read a benchmark file (the CLI's YAML format) without saving it: the screen shows it, then saves."""
        _workspace(request, connection_id)
        try:
            items = check_items(yaml.safe_load(yaml_text) or [])
        except (yaml.YAMLError, ValidationError, ValueError) as exc:
            raise _problem(exc) from exc
        return {"items": [i.model_dump(exclude_defaults=True) for i in items]}

    @router.post("/check")
    def check_gold(
        request: Request, admin: Admin, connection_id: str,
        gold_sql: Annotated[str, Body(embed=True, max_length=100_000)],
    ) -> dict[str, Any]:  # fmt: skip
        """Run an expected SQL (read-only, as the connection's account) and show what it returns."""
        workspace = _workspace(request, connection_id)
        if not _executes(workspace, connection_id):
            return {"ok": False, "error": NO_EXECUTE}
        try:
            services = workspace.services(connection_id)
            gold = gold_cache(services)
            rows = gold.rows(BenchmarkItem(id="check", category="check", question="check", gold_sql=gold_sql))
        except Exception as exc:
            return {"ok": False, "error": str(exc).strip().splitlines()[0][:500] if str(exc).strip() else repr(exc)}
        return {"ok": True, "row_count": len(rows), "rows": [[str(v) for v in r] for r in rows[:5]]}

    @router.get("/runs")
    def runs(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        return {"runs": _workspace(request, connection_id).evaluations.runs(connection_id)}

    @router.post("/runs", status_code=201)
    def start(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        workspace = _workspace(request, connection_id)
        if not _executes(workspace, connection_id):
            raise HTTPException(409, NO_EXECUTE)
        try:
            run_id = workspace.evaluations.start(
                connection_id, lambda: eval_services(workspace, connection_id), author=admin.username if admin else ""
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"id": run_id}

    @router.get("/runs/{run_id}")
    def run(request: Request, admin: Admin, connection_id: str, run_id: int) -> dict[str, Any]:
        found = _workspace(request, connection_id).evaluations.run(connection_id, run_id)
        if found is None:
            raise HTTPException(404, f"unknown run {run_id}")
        return found

    @router.post("/runs/{run_id}/cancel", status_code=204)
    def cancel(request: Request, admin: Admin, connection_id: str, run_id: int) -> None:
        _workspace(request, connection_id).evaluations.cancel(run_id)

    return router
