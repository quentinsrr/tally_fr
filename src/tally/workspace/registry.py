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
from tally.workspace.app_settings import check_overrides, effective
from tally.workspace.appdb import DATA_ACCESS, DEFAULT_PORTS, AppDatabase, Connection
from tally.workspace.directory import Directory
from tally.workspace.evaluations import Evaluations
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
        "extra_schemas": connection.extra_schemas,
        "seed_demo": False,
        "region_scope": "*",
        **{access: access in connection.data_access for access in DATA_ACCESS},
    }
    if connection.dialect == "postgres":
        # Only a read-only account is given: it also reads the catalog (what it can see is what it may query).
        update |= {"database_url": url, "reader_role": connection.username}
    return base.model_copy(update=update)


def connection_layer(connection: Connection) -> SemanticLayer:
    """Return the semantic layer of a connection (empty layer when none was written).

    Args:
        connection: The connection.

    Returns:
        The layer.

    Raises:
        ValueError: The layer's dialect differs from the connection's.
    """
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
    """Every database of the application, with their services built on demand.

    Args:
        settings: Base settings.
        appdb: The application database (opened from the settings when None).
    """

    def __init__(self, settings: Settings, appdb: AppDatabase | None = None) -> None:
        self.base_settings = settings
        """.env; `settings` = .env with the overrides saved from the Settings screen."""
        self.appdb = appdb or AppDatabase(
            settings.instance_dir / "tally.db",
            SecretBox.from_settings(settings.secret_key, settings.instance_dir / "secret.key"),
        )
        try:
            self.settings = effective(settings, self.appdb.setting_overrides())
        except ValueError as exc:  # a value saved by an older version that is no longer accepted
            log.warning("settings.overrides_ignored", error=str(exc)[:300])
            self.settings = settings
        directory = Directory(self.settings) if self.settings.ldap_url else None
        self.accounts = Accounts(self.appdb, session_hours=self.settings.session_hours, directory=directory)
        self.evaluations = Evaluations(self.appdb)
        if self.accounts.ensure_admin():
            log.warning("accounts.initial_admin", hint="log in as admin / admin and choose a password")
        self._services: dict[str, Services] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def default_id(self) -> str | None:
        """Identifier of the first connection, or None."""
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
            services.agent.example_source = lambda: self.evaluations.examples(connection_id)
            with self._guard:
                self._services[connection_id] = services
            log.info("workspace.ready", connection=connection_id, tables=len(services.catalog.tables))
            return services

    def update_settings(self, changes: dict[str, Any], *, author: str) -> None:
        """Save overrides ({key: value or None}) and rebuild every agent with them on its next question."""
        merged = {**self.appdb.setting_overrides(), **changes}
        check_overrides({k: v for k, v in merged.items() if v is not None})  # ValueError before anything is saved
        self.appdb.set_settings(changes, author=author)
        self.settings = effective(self.base_settings, self.appdb.setting_overrides())
        self.accounts.session_hours = self.settings.session_hours
        with self._guard:
            services, self._services = list(self._services.values()), {}
        for item in services:
            item.close()

    def invalidate(self, connection_id: str) -> None:
        """Drop the agent after a change: the next question rebuilds it from the saved connection."""
        with self._guard:
            services = self._services.pop(connection_id, None)
        if services is not None:
            services.close()

    def test(self, connection: Connection) -> dict[str, Any]:
        """Connect as the account and read the catalog, without saving anything."""
        try:
            rights = _probe(connection)
            catalog = introspect_schema(connection_settings(self.settings, connection), connection_layer(connection))
        except Exception as exc:  # the message goes back to the administrator
            message = _short(str(exc))
            if "ORA-01435" in message or "ORA-01918" in message:  # CURRENT_SCHEMA set to a schema that does not exist
                message = f"schéma {connection.data_schema} introuvable ({message})"
            return {"ok": False, "error": message}
        tables = sorted(catalog.tables)
        return {
            "ok": True,
            "tables": tables,
            "views": sorted(catalog.views),
            "write_rights": rights,
            "warnings": _warnings(tables, connection, rights),
        }

    def close(self) -> None:
        """Close the services of every database."""
        with self._guard:
            services, self._services = list(self._services.values()), {}
        for item in services:
            item.close()


_ORACLE_RIGHTS = """
SELECT privilege FROM session_privs
WHERE privilege NOT IN ('CREATE SESSION', 'SET CONTAINER', 'SELECT ANY TABLE', 'SELECT ANY DICTIONARY',
                        'SELECT ANY SEQUENCE', 'READ ANY TABLE', 'ALTER SESSION', 'RESTRICTED SESSION')
  AND (privilege LIKE 'CREATE%' OR privilege LIKE 'ALTER%' OR privilege LIKE 'DROP%' OR privilege LIKE 'INSERT%'
       OR privilege LIKE 'UPDATE%' OR privilege LIKE 'DELETE%' OR privilege LIKE 'EXECUTE ANY%'
       OR privilege LIKE 'GRANT%' OR privilege LIKE '%ANY TABLE' OR privilege LIKE 'LOCK%')
UNION
SELECT DISTINCT privilege || ' ON ' || table_name FROM user_tab_privs
WHERE grantee IN (USER, 'PUBLIC') AND privilege IN ('INSERT', 'UPDATE', 'DELETE', 'ALTER', 'INDEX')
  AND owner NOT IN ('SYS', 'SYSTEM')
"""
_ORACLE_ROLES = (
    "SELECT role FROM session_roles"
    " WHERE role IN ('DBA', 'RESOURCE', 'IMP_FULL_DATABASE', 'DATAPUMP_IMP_FULL_DATABASE')"
)

_POSTGRES_RIGHTS = """
SELECT 'superuser' WHERE (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
UNION ALL SELECT 'CREATEROLE' WHERE (SELECT rolcreaterole FROM pg_roles WHERE rolname = current_user)
UNION ALL SELECT 'CREATEDB' WHERE (SELECT rolcreatedb FROM pg_roles WHERE rolname = current_user)
UNION ALL SELECT 'CREATE ON SCHEMA ' || %(schema)s WHERE has_schema_privilege(current_user, %(schema)s, 'CREATE')
UNION ALL SELECT DISTINCT privilege_type || ' ON ' || table_name FROM information_schema.table_privileges
  WHERE grantee = current_user AND table_schema = %(schema)s
    AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
UNION ALL SELECT 'OWNER OF ' || tablename FROM pg_tables WHERE schemaname = %(schema)s AND tableowner = current_user
"""


def _probe(connection: Connection, timeout_s: int = 10) -> list[str]:
    """Connect once and report what the account may change.

    One direct connection (a wrong password or host fails at once: a pool would keep retrying), and what the
    account could change in the database. Tally runs every query read-only anyway; the account is the last guard.
    """
    if connection.dialect == "oracle":
        import oracledb

        from tally.backends.oracle import parse_oracle_url

        target = parse_oracle_url(connection.url())
        params = oracledb.ConnectParams(tcp_connect_timeout=timeout_s, retry_count=0)
        with oracledb.connect(user=target.user, password=target.password, dsn=target.dsn, params=params) as conn:
            cursor = conn.cursor()
            rights = [r[0] for r in cursor.execute(_ORACLE_RIGHTS)]
            rights += [f"role {r[0]}" for r in cursor.execute(_ORACLE_ROLES)]
            for schema in (connection.data_schema, *connection.extra_schemas):
                if connection.username.upper() == schema.upper():
                    rights.insert(0, f"owner of schema {schema}")
        return rights
    import psycopg

    with psycopg.connect(connection.url(), connect_timeout=timeout_s) as conn:
        found: list[str] = []
        for schema in (connection.data_schema, *connection.extra_schemas):
            for (raw,) in conn.execute(_POSTGRES_RIGHTS, {"schema": schema}).fetchall():
                right = str(raw)
                if schema != connection.data_schema and " ON " in right and not right.startswith("CREATE"):
                    right = right.replace(" ON ", f" ON {schema}.", 1)
                if right not in found:
                    found.append(right)
    return found


def summarize_rights(rights: list[str]) -> list[str]:
    """["DELETE ON a", "DELETE ON b", "superuser"] -> ["superuser", "DELETE sur 2 tables"]."""
    grouped: dict[str, int] = {}
    general: list[str] = []
    for right in rights:
        kind, sep, _ = right.partition(" ON ")
        if sep and not kind.startswith("CREATE"):
            grouped[kind] = grouped.get(kind, 0) + 1
        elif right.startswith("OWNER OF "):
            grouped["propriétaire"] = grouped.get("propriétaire", 0) + 1
        else:
            general.append(right)
    tables = [f"{kind} sur {n} table{'s' if n > 1 else ''}" for kind, n in sorted(grouped.items())]
    return general + tables


def _warnings(tables: list[str], connection: Connection, rights: list[str]) -> list[str]:
    warnings = []
    if rights:
        shown = ", ".join(summarize_rights(rights))
        warnings.append(
            f"le compte {connection.username} peut modifier la base ({shown}). Tally n'exécute que des lectures, "
            "mais un compte en lecture seule (GRANT SELECT uniquement) reste la meilleure protection."
        )
    if not tables:
        warnings.append(
            f"aucune table visible dans le schéma {connection.data_schema} pour {connection.username} "
            "(droits SELECT accordés ? nom du schéma ?)"
        )
    for schema in connection.extra_schemas:
        if schema.lower() != connection.data_schema.lower() and not any(
            t.startswith(f"{schema.lower()}.") for t in tables
        ):
            warnings.append(
                f"aucune table visible dans le schéma {schema} pour {connection.username} "
                "(droits SELECT accordés ? nom du schéma ?)"
            )
    return warnings


def _short(message: str) -> str:
    return message.strip().splitlines()[0][:300] if message.strip() else "connection failed"
