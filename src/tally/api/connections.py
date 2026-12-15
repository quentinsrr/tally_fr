"""Administration of the business databases: connections (encrypted passwords) and their semantic layers.

Everything here except the list is for administrators (api/auth.py).
"""

from __future__ import annotations

import re
from typing import Annotated, Any

import yaml
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator

from tally.api.auth import Admin, CurrentUser
from tally.llm.base import LLMError
from tally.schema.describe import ProposalError, propose_description
from tally.schema.semantic import parse_semantic_layer
from tally.services import introspect_schema, layer_problems, pii_exposure
from tally.workspace.accounts import User
from tally.workspace.appdb import DATA_ACCESS, DEFAULT_PORTS, Connection
from tally.workspace.layer_edit import all_tables_layer, apply_exposure, apply_vocabulary, exposure, vocabulary
from tally.workspace.registry import Workspace, connection_layer, connection_settings


class ConnectionIn(BaseModel):
    """A connection as the web form sends it (the password is optional on update: empty keeps the current one)."""

    id: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    dialect: str = Field(pattern="^(oracle|postgres)$")
    host: str = Field(min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(default="", max_length=512)
    """Empty on an update = keep the stored password."""
    data_schema: str = Field(min_length=1, max_length=128)
    extra_schemas: list[str] = Field(default_factory=list, max_length=50)
    """Also accepted as one string "a, b" (the form's text field)."""
    data_access: list[str] = Field(default_factory=lambda: list(DATA_ACCESS))
    """Allowed uses of the data (see tally.workspace.appdb.DATA_ACCESS); empty = SQL generator only."""

    @field_validator("extra_schemas", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        return [s for s in re.split(r"[\s,;]+", value) if s] if isinstance(value, str) else value

    def connection(self, layer_yaml: str = "") -> Connection:
        """Convert the form into a stored connection.

        Args:
            layer_yaml: The connection's semantic layer.

        Returns:
            The connection.
        """
        return Connection(
            id=self.id.strip().lower(),
            name=self.name.strip(),
            dialect=self.dialect,
            host=self.host.strip(),
            port=self.port or DEFAULT_PORTS[self.dialect],
            database=self.database.strip(),
            username=self.username.strip(),
            password=self.password,
            data_schema=self.data_schema.strip(),
            layer_yaml=layer_yaml,
            extra_schemas=list(dict.fromkeys(s.strip() for s in self.extra_schemas if s.strip())),
            data_access=[a for a in DATA_ACCESS if a in self.data_access],
        )


def _workspace(request: Request) -> Workspace:
    workspace: Workspace | None = request.app.state.workspace
    if workspace is None:
        raise HTTPException(503, "the application database is not enabled")
    return workspace


def _existing(workspace: Workspace, connection_id: str) -> Connection:
    connection = workspace.appdb.get(connection_id)
    if connection is None:
        raise HTTPException(404, f"unknown connection {connection_id!r}")
    return connection


def connection_routes() -> APIRouter:
    """Build the routes of the database screens (administrators only).

    Returns:
        The router of ``/api/connections``: connections, connection test, tables, semantic layer and its
        versions, rules and vocabulary.
    """
    router = APIRouter(prefix="/api/connections", tags=["connections"])

    @router.get("")
    def list_connections(request: Request, user: CurrentUser) -> dict[str, Any]:
        """Administrators get every connection's settings; users only the name of the databases open to them."""
        workspace = _workspace(request)
        rows = [c for c in workspace.appdb.connections() if user is None or user.can_use(c.id)]
        if user is None or user.is_admin:
            items = [c.public() for c in rows]
        else:
            items = [{"id": c.id, "name": c.name, "dialect": c.dialect} for c in rows]
        return {"default": rows[0].id if rows else None, "connections": items}

    @router.post("", status_code=201)
    def create(request: Request, admin: Admin, body: ConnectionIn) -> dict[str, Any]:
        workspace = _workspace(request)
        if workspace.appdb.get(body.id.strip().lower()) is not None:
            raise HTTPException(409, f"a connection {body.id!r} already exists")
        try:
            return workspace.appdb.save(body.connection()).public()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.put("/{connection_id}")
    def update(request: Request, admin: Admin, connection_id: str, body: ConnectionIn) -> dict[str, Any]:
        workspace = _workspace(request)
        old = _existing(workspace, connection_id)
        if body.id.strip().lower() != connection_id:
            raise HTTPException(422, "the identifier of a connection cannot change")
        try:
            saved = workspace.appdb.save(body.connection(old.layer_yaml), keep_password=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        workspace.invalidate(connection_id)
        return saved.public()

    @router.delete("/{connection_id}", status_code=204)
    def delete(request: Request, admin: Admin, connection_id: str) -> None:
        workspace = _workspace(request)
        workspace.invalidate(connection_id)
        if not workspace.appdb.delete(connection_id):
            raise HTTPException(404, f"unknown connection {connection_id!r}")

    @router.post("/test")
    def test(request: Request, admin: Admin, body: ConnectionIn) -> dict[str, Any]:
        """Try the connection as typed in the form (an empty password reuses the stored one)."""
        workspace = _workspace(request)
        connection = body.connection()
        stored = workspace.appdb.get(connection.id)
        if stored is not None:
            connection.layer_yaml = stored.layer_yaml
            if not connection.password:
                connection.password = stored.password
        try:
            connection.check()
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return workspace.test(connection)

    @router.get("/{connection_id}/layer")
    def get_layer(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        connection = _existing(_workspace(request), connection_id)
        return {"yaml": connection.layer_yaml}

    @router.put("/{connection_id}/layer")
    def put_layer(
        request: Request,
        admin: Admin,
        connection_id: str,
        yaml_text: Annotated[str, Body(embed=True, alias="yaml", max_length=2_000_000)],
        force: Annotated[bool, Body(embed=True)] = False,
        dry_run: Annotated[bool, Body(embed=True)] = False,
        source: Annotated[str, Body(embed=True, pattern="^(editor|import)$")] = "editor",
    ) -> dict[str, Any]:
        """Check a semantic layer and save it as a new version.

        Check the layer (syntax, references, against the live database), then save it unless problems are found
        (force=true saves anyway, e.g. while a grant is pending; dry_run=true only checks).
        """
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        return _check_and_save(workspace, connection, yaml_text, force, author=_name(admin), source=source,
                               dry_run=dry_run)  # fmt: skip

    @router.get("/{connection_id}/layer/versions")
    def layer_versions(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        workspace = _workspace(request)
        _existing(workspace, connection_id)
        return {"versions": workspace.appdb.layer_versions(connection_id)}

    @router.get("/{connection_id}/layer/versions/{version_id}")
    def layer_version(request: Request, admin: Admin, connection_id: str, version_id: int) -> dict[str, Any]:
        text = _workspace(request).appdb.layer_version(connection_id, version_id)
        if text is None:
            raise HTTPException(404, f"unknown version {version_id}")
        return {"id": version_id, "yaml": text}

    @router.post("/{connection_id}/layer/versions/{version_id}/restore")
    def restore_layer_version(
        request: Request,
        admin: Admin,
        connection_id: str,
        version_id: int,
        force: Annotated[bool, Body(embed=True)] = False,
    ) -> dict[str, Any]:
        """Make an old version current again (checked like any other save; the restore is itself a new version)."""
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        text = workspace.appdb.layer_version(connection_id, version_id)
        if text is None:
            raise HTTPException(404, f"unknown version {version_id}")
        return _check_and_save(workspace, connection, text, force, author=_name(admin), source=f"restore:{version_id}")

    @router.get("/{connection_id}/tables")
    def get_tables(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        """Every table the account can read: exposed or not, and the personal-data status of each column."""
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        layer = connection_layer(connection)
        try:
            catalog = introspect_schema(connection_settings(workspace.settings, connection), all_tables_layer(layer))
        except Exception as exc:
            raise HTTPException(502, f"database: {_first_lines(str(exc), 1)}") from exc
        return {"tables": exposure(catalog, layer)}

    @router.put("/{connection_id}/tables")
    def put_tables(
        request: Request,
        admin: Admin,
        connection_id: str,
        tables: Annotated[dict[str, TableExposure], Body(embed=True)],
    ) -> dict[str, Any]:
        """Expose or hide tables and mark personal-data columns (written into the semantic layer)."""
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        try:
            text = apply_exposure(connection.layer_yaml, {k: v.model_dump() for k, v in tables.items()})
        except (yaml.YAMLError, ValidationError, ValueError) as exc:
            return {"ok": False, "saved": False, "problems": [_first_lines(str(exc))]}
        return _check_and_save(workspace, connection, text, force=False, author=_name(admin), source="tables")

    @router.post("/{connection_id}/tables/{table}/propose")
    def propose(request: Request, admin: Admin, connection_id: str, table: str) -> dict[str, Any]:
        """Descriptions of a table proposed by the model from the schema alone; nothing is saved."""
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        settings = connection_settings(workspace.settings, connection)
        try:
            catalog = introspect_schema(settings, all_tables_layer(connection_layer(connection)))
        except Exception as exc:
            raise HTTPException(502, f"database: {_first_lines(str(exc), 1)}") from exc
        info = catalog.tables.get(table)
        if info is None:
            raise HTTPException(404, f"unknown table {table!r}")
        try:
            llm = workspace.services(connection_id).llm
            return propose_description(llm, info, [t for t in catalog.tables if t != table], "fr")
        except (ProposalError, LLMError) as exc:
            raise HTTPException(502, f"model: {_first_lines(str(exc), 1)}") from exc

    @router.get("/{connection_id}/vocabulary")
    def get_vocabulary(request: Request, admin: Admin, connection_id: str) -> dict[str, Any]:
        """Rules, synonyms, metrics, semantic views and joins of the layer, for the forms of the web UI."""
        connection = _existing(_workspace(request), connection_id)
        return vocabulary(connection_layer(connection))

    @router.put("/{connection_id}/vocabulary")
    def put_vocabulary(request: Request, admin: Admin, connection_id: str, body: Vocabulary) -> dict[str, Any]:
        """Replace the parts given (checked against the database like any layer change, kept as a version)."""
        workspace = _workspace(request)
        connection = _existing(workspace, connection_id)
        try:
            text = apply_vocabulary(connection.layer_yaml, body.model_dump())
        except (yaml.YAMLError, ValidationError, ValueError) as exc:
            return {"ok": False, "saved": False, "problems": [_first_lines(str(exc))]}
        return _check_and_save(workspace, connection, text, force=False, author=_name(admin), source="rules")

    return router


_Text = Annotated[str, Field(max_length=2000)]
_Words = Annotated[list[Annotated[str, Field(max_length=120)]], Field(max_length=100)]


class SynonymIn(BaseModel):
    """A term of the vocabulary and the users' words for it."""

    term: Annotated[str, Field(max_length=120)]
    words: _Words


class MetricIn(BaseModel):
    """A metric as the Rules and vocabulary screen sends it."""

    name: Annotated[str, Field(min_length=1, max_length=80)]
    description: _Text
    synonyms: _Words = Field(default_factory=list)
    view: str = ""
    sql: Annotated[str, Field(min_length=1, max_length=4000)]


class ViewIn(BaseModel):
    """A semantic view as the Rules and vocabulary screen sends it."""

    name: Annotated[str, Field(min_length=1, max_length=80)]
    description: _Text
    synonyms: _Words = Field(default_factory=list)
    notes: Annotated[list[Annotated[str, Field(max_length=1000)]], Field(max_length=50)] = Field(default_factory=list)
    columns: dict[str, Annotated[str, Field(max_length=1000)]] = Field(default_factory=dict)
    sql: Annotated[str, Field(min_length=1, max_length=20000)]


class Vocabulary(BaseModel):
    """The parts of the layer the Rules and vocabulary screen edits (None leaves a part unchanged)."""

    description: _Text | None = None
    rules: Annotated[list[Annotated[str, Field(max_length=1000)]], Field(max_length=100)] | None = None
    synonyms: Annotated[list[SynonymIn], Field(max_length=500)] | None = None
    metrics: Annotated[list[MetricIn], Field(max_length=200)] | None = None
    semantic_views: Annotated[list[ViewIn], Field(max_length=100)] | None = None
    joins: Annotated[list[tuple[str, str]], Field(max_length=500)] | None = None


class TableExposure(BaseModel):
    """Changes of one table from the Tables screen (None leaves a part unchanged)."""

    allowed: bool = True
    pii: list[str] = Field(default_factory=list, max_length=2000)
    description: str | None = Field(default=None, max_length=2000)
    synonyms: list[Annotated[str, Field(max_length=120)]] | None = Field(default=None, max_length=100)
    notes: list[Annotated[str, Field(max_length=1000)]] | None = Field(default=None, max_length=50)
    column_descriptions: dict[str, Annotated[str, Field(max_length=1000)]] | None = None


def _name(user: User | None) -> str:
    return user.username if user is not None else ""


def _check_and_save(
    workspace: Workspace,
    connection: Connection,
    yaml_text: str,
    force: bool,
    *,
    author: str,
    source: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        layer = parse_semantic_layer(yaml_text)
    except (yaml.YAMLError, ValidationError, ValueError) as exc:
        return {"ok": False, "saved": False, "problems": [_first_lines(str(exc))]}
    candidate = Connection(**{**connection.__dict__, "layer_yaml": yaml_text})
    try:
        catalog = introspect_schema(connection_settings(workspace.settings, candidate), connection_layer(candidate))
    except Exception as exc:
        return {"ok": False, "saved": False, "problems": [f"database: {_first_lines(str(exc))}"]}
    problems = layer_problems(catalog, layer)
    warnings = pii_exposure(catalog, layer)
    if dry_run or (problems and not force):
        return {"ok": not problems, "saved": False, "problems": problems, "warnings": warnings}
    if connection.layer_yaml.strip() and not workspace.appdb.layer_versions(connection.id):
        # The first change keeps what was there before (imported from a file, or saved before versions existed).
        workspace.appdb.add_layer_version(connection.id, connection.layer_yaml, author="", source="initial")
    workspace.appdb.save(candidate, keep_password=True)
    workspace.appdb.add_layer_version(connection.id, yaml_text, author=author, source=source)
    workspace.invalidate(connection.id)
    return {"ok": not problems, "saved": True, "problems": problems, "warnings": warnings}


def _first_lines(message: str, lines: int = 6) -> str:
    return "\n".join(message.strip().splitlines()[:lines])[:1000]
