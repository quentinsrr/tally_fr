"""Logging in, the current user, and the administration of accounts.

Authentication applies whenever Tally runs with its application database (the normal server mode). An app built
around a single injected Services (tests, evaluation) has no accounts.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.requests import Request as StarletteRequest

from tally.workspace.accounts import User
from tally.workspace.history import Actor, acting_as
from tally.workspace.registry import Workspace

SESSION_COOKIE = "tally_session"
Scope = MutableMapping[str, Any]
ASGIApp = Callable[[Scope, Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]], Awaitable[None]]


class ActorMiddleware:
    """Resolves the session cookie once per request: request.state.user, and the actor the history store records."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        workspace: Workspace | None = getattr(scope["app"].state, "workspace", None)
        user: User | None = None
        if workspace is not None:
            token = StarletteRequest(scope).cookies.get(SESSION_COOKIE, "")
            user = workspace.accounts.user_for(token) if token else None
        scope.setdefault("state", {})["user"] = user
        if user is None:
            await self.app(scope, receive, send)
            return
        with acting_as(Actor(user.username, user.is_admin)):
            await self.app(scope, receive, send)


def optional_workspace(request: Request) -> Workspace | None:
    workspace: Workspace | None = request.app.state.workspace
    return workspace


def current_user(request: Request) -> User | None:
    """The logged-in user; None only without an application database (no accounts in that mode)."""
    workspace = optional_workspace(request)
    if workspace is None:
        return None
    user: User | None = getattr(request.state, "user", None)
    if user is None:
        if not workspace.accounts.has_admin():
            raise HTTPException(401, "no account yet: create the first administrator (tally users create-admin)")
        raise HTTPException(401, "login required")
    return user


def require_admin(user: Annotated[User | None, Depends(current_user)]) -> User | None:
    if user is not None and not user.is_admin:
        raise HTTPException(403, "administrators only")
    return user


CurrentUser = Annotated[User | None, Depends(current_user)]
Admin = Annotated[User | None, Depends(require_admin)]


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    new: str = Field(min_length=1, max_length=256)


class UserIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    role: str = Field(default="user", pattern="^(admin|user)$")
    display_name: str = Field(default="", max_length=120)
    connections: list[str] = Field(default_factory=list, max_length=500)


class UserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern="^(admin|user)$")
    active: bool | None = None
    display_name: str | None = Field(default=None, max_length=120)
    connections: list[str] | None = Field(default=None, max_length=500)
    password: str | None = Field(default=None, max_length=256)
    """A new password set by an administrator (logs the user out everywhere)."""


def _workspace(request: Request) -> Workspace:
    workspace = optional_workspace(request)
    if workspace is None:
        raise HTTPException(404, "accounts are not enabled")
    return workspace


def auth_routes() -> APIRouter:
    router = APIRouter(tags=["accounts"])

    @router.post("/api/auth/login")
    def login(request: Request, response: Response, body: LoginIn) -> dict[str, Any]:
        workspace = _workspace(request)
        client = request.client.host if request.client else ""
        try:
            result = workspace.accounts.login(body.username, body.password, client=client)
        except PermissionError as exc:
            raise HTTPException(429, str(exc)) from exc
        if result is None:
            raise HTTPException(401, "wrong user name or password")
        user, token = result
        settings = workspace.settings
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=settings.session_hours * 3600,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            path="/",
        )
        return user.public()

    @router.post("/api/auth/logout", status_code=204)
    def logout(request: Request, response: Response) -> None:
        workspace = _workspace(request)
        token = request.cookies.get(SESSION_COOKIE, "")
        if token:
            workspace.accounts.logout(token)
        response.delete_cookie(SESSION_COOKIE, path="/")

    @router.get("/api/auth/me")
    def me(user: CurrentUser) -> dict[str, Any]:
        if user is None:
            return {"username": "", "role": "admin", "accounts": False}
        return {**user.public(), "accounts": True}

    @router.post("/api/auth/password", status_code=204)
    def change_password(request: Request, user: CurrentUser, body: PasswordIn) -> None:
        workspace = _workspace(request)
        if user is None:
            raise HTTPException(401, "login required")
        if not workspace.accounts.check_password(user.id, body.current):
            raise HTTPException(403, "the current password is wrong")
        try:
            workspace.accounts.set_password(user.id, body.new)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/api/users")
    def list_users(request: Request, admin: Admin) -> list[dict[str, Any]]:
        return [u.public() for u in _workspace(request).accounts.users()]

    @router.post("/api/users", status_code=201)
    def create_user(request: Request, admin: Admin, body: UserIn) -> dict[str, Any]:
        accounts = _workspace(request).accounts
        try:
            user = accounts.create(body.username, body.password, body.role, body.display_name)
            if body.connections:
                user = accounts.update(user.id, connections=body.connections)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return user.public()

    @router.put("/api/users/{user_id}")
    def update_user(request: Request, admin: Admin, user_id: int, body: UserUpdate) -> dict[str, Any]:
        accounts = _workspace(request).accounts
        try:
            user = accounts.update(
                user_id,
                role=body.role,
                active=body.active,
                display_name=body.display_name,
                connections=body.connections,
            )
            if body.password:
                accounts.set_password(user_id, body.password)
        except KeyError:
            raise HTTPException(404, "unknown user") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return user.public()

    @router.delete("/api/users/{user_id}", status_code=204)
    def delete_user(request: Request, admin: Admin, user_id: int) -> None:
        if admin is not None and admin.id == user_id:
            raise HTTPException(422, "you cannot delete your own account")
        try:
            if not _workspace(request).accounts.delete(user_id):
                raise HTTPException(404, "unknown user")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return router
