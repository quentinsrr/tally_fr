"""One agent per connection of the application database, built on first use and rebuilt after every change."""

from __future__ import annotations

import threading
from typing import Any
from urllib.parse import unquote, urlsplit

from tally.config import Settings
from tally.logging_config import get_logger
from tally.schema.semantic import EMPTY_LAYER, SemanticLayer, parse_semantic_layer
from tally.services import Services, build_services, introspect_schema
from tally.workspace.accounts import Accounts
from tally.workspace.appdb import DEFAULT_PORTS, AppDatabase, Connection
from tally.workspace.history import SqliteStore
from tally.workspace.secrets import SecretBox

log = get_logger(__name__)


def connection_settings(base: Settings, connection: Connection) -> Settings:
    """The server-wide settings (model, limits...) with this connection's database in place of .env's."""
    url = connection.url()
    update: dict[str, Any] = {
        "db_dialect": connection.dialect,
        "reader_database_url": url,
        "data_schema": connection.data_schema,
        "seed_demo": False,
        "region_scope": "*",
    }
    if connection.dialect == "postgres":
        # Only a read-only account is given: it also reads the catalog (what it can see is what it may query).
        update |= {"database_url": url, "reader_role": connection.username}
    return base.model_copy(update=update)


def connection_layer(connection: Connection) -> SemanticLayer:
    layer = parse_semantic_layer(connection.layer_yaml) if connection.layer_yaml.strip() else EMPTY_LAYER
    if layer.dialect != connection.dialect:
        layer = layer.model_copy(update={"dialect": connection.dialect})
    return layer


def connection_from_settings(settings: Settings, connection_id: str, name: str, layer_yaml: str = "") -> Connection:
    """The database configured in .env, as a connection (to import an existing install)."""
    url = settings.reader_database_url or settings.resolved_reader_url
    parts = urlsplit(url)
    if not parts.hostname or not parts.username:
        raise ValueError("the configured reader URL has no host or user")
    return Connection(
        id=connection_id,
        name=name,
        dialect=settings.db_dialect,
        host=parts.hostname,
        port=parts.port or DEFAULT_PORTS[settings.db_dialect],
        database=unquote(parts.path.strip("/")),
        username=unquote(parts.username),
        password=unquote(parts.password or ""),
        data_schema=settings.data_schema,
        layer_yaml=layer_yaml,
    )


class Workspace:
    def __init__(self, settings: Settings, appdb: AppDatabase | None = None) -> None:
        self.settings = settings
        self.appdb = appdb or AppDatabase(
            settings.instance_dir / "tally.db",
            SecretBox.from_settings(settings.secret_key, settings.instance_dir / "secret.key"),
        )
        self.accounts = Accounts(self.appdb, session_hours=settings.session_hours)
        self._services: dict[str, Services] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def default_id(self) -> str | None:
        connections = self.appdb.connections()
        return connections[0].id if connections else None

    def services(self, connection_id: str) -> Services:
        """The agent of a connection (built on first use: introspection and model client, a few seconds)."""
        with self._guard:
            ready = self._services.get(connection_id)
            lock = self._locks.setdefault(connection_id, threading.Lock())
        if ready is not None:
            return ready
        with lock:
            if connection_id in self._services:
                return self._services[connection_id]
            connection = self.appdb.get(connection_id)
            if connection is None:
                raise KeyError(connection_id)
            services = build_services(
                connection_settings(self.settings, connection),
                layer=connection_layer(connection),
                store=SqliteStore(self.appdb, connection_id),
                tag=f"api:{connection_id}",
            )
            with self._guard:
                self._services[connection_id] = services
            log.info("workspace.ready", connection=connection_id, tables=len(services.catalog.tables))
            return services

    def invalidate(self, connection_id: str) -> None:
        """Drop the agent after a change: the next question rebuilds it from the saved connection."""
        with self._guard:
            services = self._services.pop(connection_id, None)
        if services is not None:
            services.close()

    def test(self, connection: Connection) -> dict[str, Any]:
        """Connect as the account and read the catalog, without saving anything."""
        try:
            _probe(connection)
            catalog = introspect_schema(connection_settings(self.settings, connection), connection_layer(connection))
        except Exception as exc:  # the message goes back to the administrator
            return {"ok": False, "error": _short(str(exc))}
        tables = sorted(catalog.tables)
        return {"ok": True, "tables": tables, "views": sorted(catalog.views), "warnings": _warnings(tables, connection)}

    def close(self) -> None:
        with self._guard:
            services, self._services = list(self._services.values()), {}
        for item in services:
            item.close()


def _probe(connection: Connection, timeout_s: int = 10) -> None:
    """One direct connection, so a wrong password or host fails at once (a pool would keep retrying)."""
    if connection.dialect == "oracle":
        import oracledb

        from tally.backends.oracle import parse_oracle_url

        target = parse_oracle_url(connection.url())
        params = oracledb.ConnectParams(tcp_connect_timeout=timeout_s, retry_count=0)
        oracledb.connect(user=target.user, password=target.password, dsn=target.dsn, params=params).close()
    else:
        import psycopg

        psycopg.connect(connection.url(), connect_timeout=timeout_s).close()


def _warnings(tables: list[str], connection: Connection) -> list[str]:
    if not tables:
        return [f"no table visible in schema {connection.data_schema} for {connection.username} (grants? schema?)"]
    return []


def _short(message: str) -> str:
    return message.strip().splitlines()[0][:300] if message.strip() else "connection failed"
