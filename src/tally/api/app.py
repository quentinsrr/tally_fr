"""The FastAPI application.

FastAPI application: ask (JSON and server-sent events), conversations, saved questions, schema and semantic layer,
validator, audit log and evaluation results.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from tally.agent.store import SavedQuestion
from tally.api.auth import ActorMiddleware, CurrentUser, auth_routes
from tally.api.connections import connection_routes
from tally.api.eval_routes import eval_routes
from tally.api.evaluation import load_results
from tally.api.runs import MAX_RUNNING_PER_USER, Run, Runs
from tally.api.settings_routes import settings_routes
from tally.config import Settings, get_settings
from tally.llm.gpu_queue import Cancelled, stoppable
from tally.logging_config import configure_logging, get_logger
from tally.services import Services, build_services
from tally.sql.expand import expand_views
from tally.workspace.accounts import User
from tally.workspace.history import SYSTEM, Actor, SqliteStore, acting_as
from tally.workspace.registry import Workspace

log = get_logger(__name__)


class Clarification(BaseModel):
    """The option picked for an ambiguous term."""

    id: str = Field(max_length=100)
    value: str = Field(max_length=200)


class AskRequest(BaseModel):
    """A question sent to ``/api/ask``."""

    question: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)
    clarification: Clarification | None = None
    sql_only: bool = False
    """Write and check the SQL, do not run it (the user's « SQL seulement »)."""
    language: Literal["en", "fr"] | None = None
    """Language of the user's interface, for the step titles (the answer keeps the database's language)."""
    thread: str = Field(default="", max_length=64)
    """The browser's key for the conversation tab, given back by ``/api/runs`` after a reload."""


class FeedbackIn(BaseModel):
    """A user's rating of an answer: 1 right, -1 wrong, 0 none."""

    rating: Literal[-1, 0, 1]
    comment: str = Field(default="", max_length=1000)


class TitleIn(BaseModel):
    """A new title for a conversation."""

    title: str = Field(min_length=1, max_length=200)


class SavedIn(BaseModel):
    """A question to keep in the library."""

    question: str = Field(min_length=1, max_length=2000)
    description: str = Field(default="", max_length=500)
    category: str = Field(default="", max_length=100)


class ValidateRequest(BaseModel):
    """SQL to check with the validator, without running it."""

    sql: str = Field(min_length=1, max_length=20000)


def get_services(
    request: Request,
    user: CurrentUser,
    connection: Annotated[str | None, Query(max_length=40)] = None,
    x_tally_connection: Annotated[str | None, Header(max_length=40)] = None,
) -> Services:
    """Return the services of the connection the request asks for.

    The agent of the requested connection (?connection= or X-Tally-Connection), else the first one the user may
    query; with no connection in the application database, the single database configured in .env.
    """
    workspace: Workspace | None = request.app.state.workspace
    wanted = connection or x_tally_connection
    if workspace is not None and (wanted or request.app.state.services is None):
        allowed = [c.id for c in workspace.appdb.connections() if user is None or user.can_use(c.id)]
        if wanted and wanted not in allowed:
            known = workspace.appdb.get(wanted) is not None
            raise HTTPException(403 if known else 404, f"{'no access to' if known else 'unknown'} database {wanted!r}")
        target = wanted or (allowed[0] if allowed else None)
        if target is None and workspace.default_id() is not None:
            raise HTTPException(403, "no database is open to you yet: ask an administrator")
        if target is not None:
            try:
                return workspace.services(target)
            except KeyError:
                raise HTTPException(404, f"unknown connection {target!r}") from None
            except Exception as exc:
                log.warning("workspace.unavailable", connection=target, error=str(exc)[:300])
                raise HTTPException(503, f"database {target!r} unavailable: {str(exc).splitlines()[0][:200]}") from exc
    services: Services | None = request.app.state.services
    if services is None:
        raise HTTPException(503, "no database configured: add one in Bases de données")
    return services


Svc = Annotated[Services, Depends(get_services)]


def _check_conversation(svc: Services, conversation_id: str | None) -> None:
    """A follow-up must continue one of the asker's own conversations (ids come from the browser)."""
    if conversation_id and isinstance(svc.store, SqliteStore) and not svc.store.owns(conversation_id):
        raise HTTPException(404, "conversation not found")


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def create_app(
    services: Services | None = None, settings: Settings | None = None, workspace: Workspace | None = None
) -> FastAPI:
    """Build the FastAPI application.

    Args:
        services: Services of a single database (tests, or the ``.env`` database).
        settings: The settings (default: from the environment).
        workspace: The multi-database workspace (default: built from the settings at startup).

    Returns:
        The application.
    """
    settings = settings or (services.settings if services else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if getattr(app.state, "services", None) is None and app.state.workspace is None:
            configure_logging(settings.log_level, settings.log_format)
            app.state.workspace = Workspace(settings)
            app.state.workspace.evaluations.mark_interrupted()
            if app.state.workspace.default_id() is None:
                # No connection in the application database yet: the database of .env, as before.
                app.state.services = await asyncio.to_thread(build_services, settings, tag="api")
        if app.state.workspace is not None:
            resume(app.state.workspace)
        yield
        if app.state.services is not None:
            app.state.services.close()
        if app.state.workspace is not None:
            app.state.workspace.close()

    app = FastAPI(
        title="Tally",
        version="0.1.0",
        description="Ask your database questions in plain English and get checked SQL, a chart and an answer.",
        lifespan=lifespan,
    )
    app.state.services = services
    app.state.workspace = workspace
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Tally-Connection"],
    )

    @app.get("/health")
    def health(svc: Svc) -> dict[str, Any]:
        s = svc.settings
        return {
            "status": "ok",
            "model": svc.llm.label,
            "provider": s.llm_provider,
            "free_only": s.require_free_models,
            "semantic_layer": s.semantic_layer,
            "retrieval_mode": s.retrieval_mode,
            "clarify_policy": s.clarify_policy,
            "region_scope": s.region_scope,
            "today": s.effective_today.isoformat(),
            "tables": len(svc.catalog.tables),
            "views": len(svc.catalog.views),
            "company": svc.layer.company,
            "currency": svc.layer.reporting.currency,
            "language": svc.layer.reporting.language,
        }

    # ---- asking ---------------------------------------------------------------------------------------------
    @app.post("/api/ask")
    def ask(body: AskRequest, svc: Svc) -> dict[str, Any]:
        _check_conversation(svc, body.conversation_id)
        clarification = body.clarification.model_dump() if body.clarification else None
        result = svc.agent.run(
            body.question,
            conversation_id=body.conversation_id,
            clarification=clarification,
            sql_only=body.sql_only,
            steps_language=body.language,
        )
        return result.to_dict()

    runs = Runs()
    app.state.runs = runs

    def owner(user: User | None) -> str:
        return user.username if user is not None else ""

    def follow(run_id: str, first: dict[str, Any] | None, user: User | None) -> StreamingResponse:
        run = runs.get(run_id, owner(user))
        if run is None:
            raise HTTPException(404, "question not found")

        async def events() -> AsyncIterator[str]:
            if first is not None:
                yield _sse("run", first)
            async for item in runs.follow(run):
                yield _sse(*item)

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    def launch(svc: Services, body: AskRequest, *, asker: str, connection: str, run_id: str | None = None) -> Run:
        """Start a question in its own thread; its events go to the runs registry."""
        if body.conversation_id is None:  # created now: a question asked again after a restart continues it
            body = body.model_copy(update={"conversation_id": svc.store.new_conversation(body.question[:200])})
        clarification = body.clarification.model_dump() if body.clarification else None
        run = runs.start(owner=asker, connection=connection, thread=body.thread, question=body.question,
                         conversation_id=body.conversation_id, request=body.model_dump(), run_id=run_id)  # fmt: skip

        def work() -> None:
            try:

                def emit(event: str, data: Any) -> None:
                    runs.emit(run, event, data)

                with stoppable(run.stop):
                    svc.agent.run(body.question, conversation_id=body.conversation_id, clarification=clarification,
                                  emit=emit, sql_only=body.sql_only, steps_language=body.language)  # fmt: skip
            except Cancelled:
                log.info("ask.cancelled", run=run.id)
                runs.emit(run, "error", {"error": "cancelled"})
            except Exception as exc:  # report, never hang the stream
                log.exception("ask.failed")
                runs.emit(run, "error", {"error": type(exc).__name__})
            finally:
                if not run.done:
                    runs.emit(run, "error", {"error": "the question ended without a result"})

        # The thread runs in a copy of the current context: the history store knows who is asking.
        context = contextvars.copy_context()
        threading.Thread(target=context.run, args=(work,), daemon=True).start()
        return run

    def resume(workspace: Workspace) -> None:
        """Ask again the questions a stopped server left unfinished, on behalf of their askers."""
        runs.attach(workspace.appdb)
        users = {u.username: u for u in workspace.accounts.users()}
        for left in runs.leftovers():
            user = users.get(left["owner"])
            try:
                if left["owner"] and (user is None or not user.active or not user.can_use(left["connection"])):
                    raise PermissionError(f"{left['owner']} may no longer ask {left['connection']}")
                svc = workspace.services(left["connection"])
                body = AskRequest.model_validate(left["request"])
                with acting_as(Actor(user.username, user.is_admin) if user else SYSTEM):
                    launch(svc, body, asker=left["owner"], connection=left["connection"], run_id=left["id"])
                log.info("ask.resumed", run=left["id"], connection=left["connection"])
            except Exception as exc:
                log.warning("ask.not_resumed", run=left["id"], error=str(exc)[:300])
                runs.drop(left["id"])

    @app.post("/api/ask/stream")
    def ask_stream(body: AskRequest, svc: Svc, request: Request, user: CurrentUser) -> StreamingResponse:
        """Start a question and stream it; it goes on if the page leaves (see ``/api/runs``)."""
        _check_conversation(svc, body.conversation_id)
        if runs.running(owner(user)) >= MAX_RUNNING_PER_USER:
            raise HTTPException(429, f"{MAX_RUNNING_PER_USER} questions already running: wait for one to finish")
        connection = request.query_params.get("connection") or request.headers.get("x-tally-connection") or ""
        run = launch(svc, body, asker=owner(user), connection=connection)
        return follow(run.id, run.summary(), user)

    @app.get("/api/runs")
    def my_runs(user: CurrentUser) -> list[dict[str, Any]]:
        """The asker's questions running or just finished, to put back on a reloaded page."""
        return runs.mine(owner(user))

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str, user: CurrentUser) -> dict[str, bool]:
        """Stop one of the asker's questions: it leaves the model queue, or ends at its next step."""
        if not runs.cancel(run_id, owner(user)):
            raise HTTPException(404, "no such question running")
        return {"stopping": True}

    @app.get("/api/runs/{run_id}/stream")
    def run_stream(run_id: str, user: CurrentUser) -> StreamingResponse:
        """Replay a question's events from the start, then follow it to the end."""
        return follow(run_id, None, user)

    @app.get("/api/conversations")
    def conversations(svc: Svc, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict[str, Any]]:
        return svc.store.conversations(limit)

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str, svc: Svc) -> dict[str, Any]:
        turns = svc.store.turns(conversation_id)
        if not turns:
            raise HTTPException(404, "conversation not found")
        ratings = getattr(svc.store, "ratings", None)
        feedback = ratings(conversation_id) if ratings else {}
        return {"id": conversation_id, "turns": [t.to_dict() for t in turns], "feedback": feedback}

    @app.put("/api/turns/{turn_id}/feedback")
    def rate_turn(turn_id: str, body: FeedbackIn, svc: Svc) -> dict[str, Any]:
        """Rate the answer of one of my turns; a 👎 goes to the administrators' list."""
        rate = getattr(svc.store, "rate", None)
        if rate is None or not rate(turn_id, body.rating, body.comment):
            raise HTTPException(404, "answer not found")
        return {"turn_id": turn_id, "rating": body.rating}

    @app.patch("/api/conversations/{conversation_id}")
    def rename_conversation(conversation_id: str, body: TitleIn, svc: Svc) -> dict[str, Any]:
        rename = getattr(svc.store, "rename", None)
        if rename is None or not rename(conversation_id, body.title):
            raise HTTPException(404, "conversation not found")
        return {"id": conversation_id, "title": " ".join(body.title.split())}

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str, svc: Svc) -> None:
        delete = getattr(svc.store, "delete_conversation", None)
        if delete is None or not delete(conversation_id):
            raise HTTPException(404, "conversation not found")

    # ---- saved questions --------------------------------------------------------------------------------------
    @app.get("/api/saved")
    def saved(svc: Svc) -> list[dict[str, Any]]:
        return [s.to_dict() for s in svc.store.saved()]

    @app.post("/api/saved", status_code=201)
    def add_saved(body: SavedIn, svc: Svc) -> dict[str, Any]:
        item = svc.store.add_saved(SavedQuestion(question=body.question, description=body.description,
                                                 category=body.category))  # fmt: skip
        return item.to_dict()

    @app.delete("/api/saved/{saved_id}", status_code=204)
    def delete_saved(saved_id: int, svc: Svc) -> None:
        if not svc.store.delete_saved(saved_id):
            raise HTTPException(404, "saved question not found")

    # ---- schema, validator, audit, evaluation ---------------------------------------------------------------
    @app.get("/api/schema")
    def schema(svc: Svc) -> dict[str, Any]:
        layer = svc.layer
        data = svc.catalog.to_json()
        for table in data["tables"]:
            for column in table["columns"]:
                if column["pii"]:
                    column["samples"] = []
        return {
            "company": layer.company,
            "description": layer.description,
            "reporting": layer.reporting.model_dump(),
            "rules": [" ".join(r.split()) for r in layer.rules],
            "synonyms": layer.synonyms,
            "metrics": {name: m.model_dump() for name, m in layer.metrics.items()},
            "ambiguities": [a.model_dump() for a in layer.ambiguities],
            **data,
        }

    @app.post("/api/validate")
    def validate(body: ValidateRequest, svc: Svc) -> dict[str, Any]:
        """Static validation only: nothing is executed."""
        views = {n: v.sql for n, v in svc.catalog.views.items()} if svc.settings.semantic_layer else {}
        expansion = expand_views(body.sql, views, svc.validator.dialect)
        result = svc.validator.validate(expansion.sql)
        return {**result.to_dict(), "views_expanded": expansion.views}

    @app.get("/api/audit")
    def audit(svc: Svc, limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> list[dict[str, Any]]:
        records = [r.to_dict() for r in svc.store.audit_log(limit)]
        if isinstance(svc.store, SqliteStore):
            users = svc.store.audit_users(limit * 2)
            for record in records:
                record["username"] = users.get(record["id"], "")
        return records

    @app.get("/api/eval")
    def evaluation(svc: Svc) -> dict[str, Any]:
        return load_results(svc.settings.results_dir)

    app.include_router(connection_routes())
    app.include_router(auth_routes())
    app.include_router(settings_routes())
    app.include_router(eval_routes())
    app.add_middleware(ActorMiddleware)

    return app


def create_default_app() -> FastAPI:
    """Build the application from the environment (the entry point of ``uvicorn``)."""
    return create_app(settings=get_settings())
