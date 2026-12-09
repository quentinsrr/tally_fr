"""API of the Settings screen.

The Settings screen: model and limits (saved in the application database), backups, and what the deployment
looks like (HTTPS cookie, where the secret key lives). Administrators only.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import ValidationError

from tally.api.auth import Admin
from tally.llm.gpu_queue import gpu_queue
from tally.llm.ollama import installed_models, loaded_models
from tally.workspace.app_settings import describe
from tally.workspace.backup import create_backup, list_backups
from tally.workspace.registry import Workspace


def _workspace(request: Request) -> Workspace:
    workspace: Workspace | None = request.app.state.workspace
    if workspace is None:
        raise HTTPException(503, "the application database is not enabled")
    return workspace


def settings_routes() -> APIRouter:
    """Build the routes of the settings screen.

    Returns:
        The router.
    """
    router = APIRouter(prefix="/api/settings", tags=["settings"])

    @router.get("")
    def get_settings(request: Request, admin: Admin) -> dict[str, Any]:
        workspace = _workspace(request)
        return _state(workspace)

    @router.put("")
    def put_settings(
        request: Request, admin: Admin, changes: Annotated[dict[str, Any], Body(embed=True)]
    ) -> dict[str, Any]:
        """{key: value}; null = back to the value of .env. Every agent is rebuilt on its next question."""
        workspace = _workspace(request)
        model = changes.get("llm_model")
        if model and workspace.settings.llm_provider == "ollama":
            installed = _models(workspace)
            if installed is not None and model not in installed:
                raise HTTPException(422, f"model {model!r} is not installed in Ollama (ollama pull {model})")
        try:
            workspace.update_settings(changes, author=admin.username if admin else "")
        except (ValidationError, ValueError) as exc:
            raise HTTPException(422, _first_error(exc)) from exc
        return _state(workspace)

    @router.post("/backups", status_code=201)
    def backup_now(request: Request, admin: Admin) -> dict[str, Any]:
        workspace = _workspace(request)
        path = create_backup(workspace.appdb.path, workspace.settings.instance_dir / "backups")
        return {"name": path.name, "backups": list_backups(path.parent)}

    return router


def _state(workspace: Workspace) -> dict[str, Any]:
    settings = workspace.settings
    return {
        **describe(workspace.base_settings, workspace.appdb.setting_overrides()),
        "provider": settings.llm_provider,
        "models": _models(workspace),
        "loaded": _loaded(workspace),
        "queue": gpu_queue().state() if settings.llm_provider == "ollama" else None,
        "server": {
            "cookie_secure": settings.cookie_secure,
            "secret_key": "variable TALLY_SECRET_KEY" if settings.secret_key else "fichier instance/secret.key",
            "cors_origins": settings.cors_origins,
        },
        "backups": list_backups(settings.instance_dir / "backups"),
    }


def _loaded(workspace: Workspace) -> list[dict[str, Any]] | None:
    """Where the loaded models run (share in graphics memory), like `ollama ps`."""
    settings = workspace.settings
    if settings.llm_provider != "ollama":
        return None
    try:
        return loaded_models(settings.ollama_base_url)
    except Exception:
        return None


def _models(workspace: Workspace) -> list[str] | None:
    """Models installed in Ollama (None: another provider, or Ollama unreachable)."""
    settings = workspace.settings
    if settings.llm_provider != "ollama":
        return None
    try:
        return sorted(installed_models(settings.ollama_base_url, timeout=3.0))
    except Exception:
        return None


def _first_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        error = exc.errors()[0]
        return f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
    return str(exc).splitlines()[0][:300]
