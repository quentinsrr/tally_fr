"""Tally's application database (SQLite, stdlib): the connections to the business databases and their semantic layers.

Passwords are stored encrypted (SecretBox) and never returned by `public()`. One SQLite file, so a server install needs
no extra database; back up instance/ (the file and the secret key) together.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tally.workspace.secrets import SecretBox

DIALECTS = ("oracle", "postgres")
DEFAULT_PORTS = {"oracle": 1521, "postgres": 5432}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")
DATA_ACCESS = ("allow_explain", "allow_execute", "show_rows", "send_rows_to_model")
"""What Tally may do with the data of a connection (each one can be switched off by an administrator)."""
_MIGRATIONS = {
    "extra_schemas": "ALTER TABLE connections ADD COLUMN extra_schemas TEXT NOT NULL DEFAULT ''",
    "data_access": f"ALTER TABLE connections ADD COLUMN data_access TEXT NOT NULL DEFAULT '{','.join(DATA_ACCESS)}'",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    dialect      TEXT NOT NULL,
    host         TEXT NOT NULL,
    port         INTEGER NOT NULL,
    database     TEXT NOT NULL,
    username     TEXT NOT NULL,
    password_enc TEXT NOT NULL DEFAULT '',
    data_schema  TEXT NOT NULL,
    layer_yaml   TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS layer_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id TEXT NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    yaml          TEXT NOT NULL,
    author        TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS layer_versions_by_connection ON layer_versions (connection_id, id);
CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""
KEEP_VERSIONS = 200
"""Layer versions kept per connection (the oldest are dropped)."""


@dataclass
class Connection:
    """One business database Tally may query, as an administrator described it."""

    id: str
    name: str
    dialect: str
    host: str
    port: int
    database: str
    """Oracle: the service name (FREEPDB1, ORCL...). PostgreSQL: the database name."""
    username: str
    """A read-only account: Tally checks every query, the account is the last line of defence."""
    data_schema: str
    """The schema that owns the tables (unqualified names resolve to it)."""
    password: str = field(default="", repr=False)
    layer_yaml: str = ""
    extra_schemas: list[str] = field(default_factory=list)
    """Other schemas of the same database open to questions; their tables are written schema.table."""
    data_access: list[str] = field(default_factory=lambda: list(DATA_ACCESS))
    """Allowed uses of the data, among DATA_ACCESS: all by default; none = a pure SQL generator."""
    created_at: str = ""
    updated_at: str = ""

    def check(self) -> None:
        """Check the identifier, dialect and fields of the connection.

        Raises:
            ValueError: With the first problem found.
        """
        if not _SLUG.match(self.id):
            raise ValueError("identifier: lower-case letters, digits, - and _ (40 characters at most)")
        if self.dialect not in DIALECTS:
            raise ValueError(f"database type: one of {', '.join(DIALECTS)}")
        for label, value in (("name", self.name), ("host", self.host), ("database", self.database),
                             ("user", self.username), ("schema", self.data_schema)):  # fmt: skip
            if not value.strip():
                raise ValueError(f"{label}: required")
        for schema in (self.data_schema, *self.extra_schemas):
            if not _IDENTIFIER.match(schema.strip()):
                raise ValueError(f"schema {schema!r}: letters, digits and _ only (no quotes)")
        if not 0 < self.port < 65536:
            raise ValueError("port: between 1 and 65535")

    def url(self) -> str:
        """The reader URL (with the password: never logged, never returned to the browser)."""
        scheme = "oracle" if self.dialect == "oracle" else "postgresql"
        credentials = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}"
        return f"{scheme}://{credentials}@{self.host}:{self.port}/{quote(self.database, safe='')}"

    def public(self) -> dict[str, Any]:
        """Return the connection without its password (for the API)."""
        data = asdict(self)
        data.pop("password")
        data.pop("layer_yaml")
        data["has_password"] = bool(self.password)
        data["has_layer"] = bool(self.layer_yaml.strip())
        return data


class AppDatabase:
    """The application database (SQLite): connections, layers and versions, accounts, history, settings.

    Passwords of the databases are encrypted with the secret key.

    Args:
        path: The SQLite file (created with mode 600).
        box: Encrypts and decrypts the passwords.
    """

    def __init__(self, path: Path, box: SecretBox) -> None:
        self.path = path
        self.box = box
        self._lock = threading.Lock()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)  # encrypted passwords, layers and later accounts: owner only
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(connections)")}
            for column, statement in _MIGRATIONS.items():
                if column not in columns:
                    conn.execute(statement)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """One SQLite connection in a transaction (committed on success). Shared by accounts and history."""
        with self._connect() as conn:
            yield conn

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _row(self, row: sqlite3.Row) -> Connection:
        data = dict(row)
        data["password"] = self.box.decrypt(data.pop("password_enc"))
        data["extra_schemas"] = [s for s in (data.get("extra_schemas") or "").split(",") if s]
        data["data_access"] = [s for s in (data.get("data_access") or "").split(",") if s in DATA_ACCESS]
        return Connection(**data)

    def connections(self) -> list[Connection]:
        """Return every connection, by name."""
        with self._connect() as conn:
            return [self._row(r) for r in conn.execute("SELECT * FROM connections ORDER BY name")]

    def get(self, connection_id: str) -> Connection | None:
        """Return a connection.

        Args:
            connection_id: Its identifier.

        Returns:
            The connection (password decrypted), or None.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()
        return self._row(row) if row else None

    def save(self, connection: Connection, *, keep_password: bool = False) -> Connection:
        """Insert or update. keep_password: an empty password in an update keeps the stored one."""
        connection.check()
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            old = conn.execute("SELECT password_enc, created_at FROM connections WHERE id = ?", (connection.id,))
            existing = old.fetchone()
            password_enc = self.box.encrypt(connection.password)
            if existing and keep_password and not connection.password:
                password_enc = existing["password_enc"]
                connection.password = self.box.decrypt(password_enc)
            connection.created_at = existing["created_at"] if existing else now
            connection.updated_at = now
            conn.execute(
                # An upsert, not INSERT OR REPLACE: a replace deletes the row first, and with it (ON DELETE CASCADE)
                # the layer versions of the connection.
                "INSERT INTO connections (id, name, dialect, host, port, database, username, password_enc,"
                " data_schema, layer_yaml, created_at, updated_at, extra_schemas, data_access)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET name = excluded.name, dialect = excluded.dialect,"
                " host = excluded.host, port = excluded.port, database = excluded.database,"
                " username = excluded.username, password_enc = excluded.password_enc,"
                " data_schema = excluded.data_schema, layer_yaml = excluded.layer_yaml,"
                " updated_at = excluded.updated_at, extra_schemas = excluded.extra_schemas,"
                " data_access = excluded.data_access",
                (
                    connection.id,
                    connection.name,
                    connection.dialect,
                    connection.host,
                    connection.port,
                    connection.database,
                    connection.username,
                    password_enc,
                    connection.data_schema,
                    connection.layer_yaml,
                    connection.created_at,
                    connection.updated_at,
                    ",".join(connection.extra_schemas),
                    ",".join(a for a in DATA_ACCESS if a in connection.data_access),
                ),
            )
        return connection

    def add_layer_version(self, connection_id: str, yaml_text: str, *, author: str, source: str) -> int | None:
        """Keep a copy of a saved layer. Nothing is added when it equals the latest version."""
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            last = conn.execute(
                "SELECT yaml FROM layer_versions WHERE connection_id = ? ORDER BY id DESC LIMIT 1", (connection_id,)
            ).fetchone()
            if last is not None and last["yaml"] == yaml_text:
                return None
            cursor = conn.execute(
                "INSERT INTO layer_versions (connection_id, yaml, author, source, created_at) VALUES (?, ?, ?, ?, ?)",
                (connection_id, yaml_text, author, source, now),
            )
            conn.execute(
                "DELETE FROM layer_versions WHERE connection_id = ? AND id NOT IN"
                " (SELECT id FROM layer_versions WHERE connection_id = ? ORDER BY id DESC LIMIT ?)",
                (connection_id, connection_id, KEEP_VERSIONS),
            )
            return int(cursor.lastrowid or 0)

    def layer_versions(self, connection_id: str) -> list[dict[str, Any]]:
        """Newest first, without the text (lines and size instead)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, author, source, created_at, length(yaml) AS size,"
                " length(yaml) - length(replace(yaml, char(10), '')) AS lines"
                " FROM layer_versions WHERE connection_id = ? ORDER BY id DESC",
                (connection_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def layer_version(self, connection_id: str, version_id: int) -> str | None:
        """Return the YAML of a version of a connection's layer.

        Args:
            connection_id: The connection.
            version_id: The version.

        Returns:
            The YAML, or None.
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT yaml FROM layer_versions WHERE connection_id = ? AND id = ?", (connection_id, version_id)
            ).fetchone()
        return str(row["yaml"]) if row else None

    def setting_overrides(self) -> dict[str, Any]:
        """Return the settings changed from the Settings screen."""
        with self._connect() as conn:
            return {r["key"]: json.loads(r["value"]) for r in conn.execute("SELECT key, value FROM app_settings")}

    def set_settings(self, changes: dict[str, Any], *, author: str) -> None:
        """{key: value}; None removes the override (back to .env)."""
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            for key, value in changes.items():
                if value is None:
                    conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                else:
                    conn.execute(
                        "INSERT INTO app_settings (key, value, updated_by, updated_at) VALUES (?, ?, ?, ?)"
                        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_by = excluded.updated_by,"
                        " updated_at = excluded.updated_at",
                        (key, json.dumps(value), author, now),
                    )

    def delete(self, connection_id: str) -> bool:
        """Delete a connection (its layer versions and user access go with it).

        Args:
            connection_id: The connection.

        Returns:
            True if it existed.
        """
        with self._lock, self._connect() as conn:
            return conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,)).rowcount > 0
