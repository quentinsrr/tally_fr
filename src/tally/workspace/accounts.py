"""Accounts of the people who use a shared Tally: administrators manage the databases and the accounts, users ask
questions on the databases they were given.

Passwords are hashed with scrypt (stdlib). A session is a random token in an HttpOnly cookie; only its SHA-256 is
stored, so a copy of the application database does not let anyone log in.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from tally.workspace.appdb import AppDatabase

ROLES = ("admin", "user")
MIN_PASSWORD = 10
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}

ACCOUNTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS connection_access (
    user_id        INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    connection_id  TEXT NOT NULL REFERENCES connections (id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, connection_id)
);
"""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=64 * 1024 * 1024, **_SCRYPT)
    encoded = [base64.b64encode(x).decode() for x in (salt, digest)]
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${encoded[0]}${encoded[1]}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), maxmem=64 * 1024 * 1024
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def check_password_strength(password: str, username: str = "") -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password: at least {MIN_PASSWORD} characters")
    if username and username.lower() in password.lower():
        raise ValueError("password: must not contain the user name")


@dataclass
class User:
    id: int
    username: str
    display_name: str
    role: str
    active: bool
    created_at: str
    connections: list[str] = field(default_factory=list)
    """Databases this user may query (administrators may query all)."""

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def can_use(self, connection_id: str) -> bool:
        return self.is_admin or connection_id in self.connections

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name or self.username,
            "role": self.role,
            "active": self.active,
            "created_at": self.created_at,
            "connections": self.connections,
        }


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Accounts:
    def __init__(self, appdb: AppDatabase, *, session_hours: int = 12) -> None:
        self.appdb = appdb
        self.session_hours = session_hours
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        with appdb.connect() as conn:
            conn.executescript(ACCOUNTS_SCHEMA)

    # ---- users ---------------------------------------------------------------------------------------------------
    def _user(self, conn: sqlite3.Connection, row: sqlite3.Row) -> User:
        access = conn.execute(
            "SELECT connection_id FROM connection_access WHERE user_id = ? ORDER BY connection_id", (row["id"],)
        )
        return User(
            id=row["id"],
            username=row["username"],
            display_name=row["display_name"],
            role=row["role"],
            active=bool(row["active"]),
            created_at=row["created_at"],
            connections=[r["connection_id"] for r in access],
        )

    def users(self) -> list[User]:
        with self.appdb.connect() as conn:
            return [self._user(conn, r) for r in conn.execute("SELECT * FROM users ORDER BY username")]

    def get(self, user_id: int) -> User | None:
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._user(conn, row) if row else None

    def has_admin(self) -> bool:
        with self.appdb.connect() as conn:
            return conn.execute("SELECT 1 FROM users WHERE role = 'admin' AND active = 1").fetchone() is not None

    def create(self, username: str, password: str, role: str = "user", display_name: str = "") -> User:
        username = username.strip().lower()
        if not _USERNAME.match(username):
            raise ValueError("user name: 2 to 64 lower-case letters, digits, '.', '-' or '_'")
        if role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        check_password_strength(password, username)
        with self.appdb.connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise ValueError(f"user {username!r} already exists")
            cursor = conn.execute(
                "INSERT INTO users (username, display_name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (username, display_name.strip(), hash_password(password), role, _now().isoformat(timespec="seconds")),
            )
            user_id = int(cursor.lastrowid or 0)
        user = self.get(user_id)
        assert user is not None
        return user

    def update(
        self,
        user_id: int,
        *,
        role: str | None = None,
        active: bool | None = None,
        display_name: str | None = None,
        connections: list[str] | None = None,
    ) -> User:
        user = self.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if role is not None and role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        demoted = user.is_admin and ((role is not None and role != "admin") or active is False)
        with self.appdb.connect() as conn:
            if demoted and self._other_admins(conn, user_id) == 0:
                raise ValueError("the last active administrator cannot be removed or demoted")
            if role is not None:
                conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            if display_name is not None:
                conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (display_name.strip(), user_id))
            if active is not None:
                conn.execute("UPDATE users SET active = ? WHERE id = ?", (int(active), user_id))
                if not active:
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            if connections is not None:
                known = {r["id"] for r in conn.execute("SELECT id FROM connections")}
                unknown = sorted(set(connections) - known)
                if unknown:
                    raise ValueError(f"unknown connection(s): {', '.join(unknown)}")
                conn.execute("DELETE FROM connection_access WHERE user_id = ?", (user_id,))
                conn.executemany(
                    "INSERT INTO connection_access (user_id, connection_id) VALUES (?, ?)",
                    [(user_id, c) for c in sorted(set(connections))],
                )
        updated = self.get(user_id)
        assert updated is not None
        return updated

    def set_password(self, user_id: int, password: str) -> None:
        user = self.get(user_id)
        if user is None:
            raise KeyError(user_id)
        check_password_strength(password, user.username)
        with self.appdb.connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))  # log out everywhere

    def check_password(self, user_id: int, password: str) -> bool:
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        return row is not None and verify_password(password, row["password_hash"])

    def delete(self, user_id: int) -> bool:
        user = self.get(user_id)
        if user is None:
            return False
        with self.appdb.connect() as conn:
            if user.is_admin and user.active and self._other_admins(conn, user_id) == 0:
                raise ValueError("the last active administrator cannot be removed or demoted")
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return True

    @staticmethod
    def _other_admins(conn: sqlite3.Connection, user_id: int) -> int:
        row = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1 AND id != ?", (user_id,)
        ).fetchone()
        return int(row[0])

    # ---- sessions ------------------------------------------------------------------------------------------------
    def login(self, username: str, password: str, *, client: str = "") -> tuple[User, str] | None:
        """(user, session token) or None. Five failures in 5 minutes lock the name (and the client) for 5 minutes."""
        username = username.strip().lower()
        keys = [f"user:{username}", f"client:{client}"] if client else [f"user:{username}"]
        if any(self._locked(k) for k in keys):
            raise PermissionError("too many failed attempts: try again in a few minutes")
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            stored = row["password_hash"] if row else hash_password("timing-equaliser")
            ok = verify_password(password, stored) and row is not None and bool(row["active"])
            if not ok:
                for key in keys:
                    self._fail(key)
                return None
            token = secrets.token_urlsafe(32)
            expires = _now() + dt.timedelta(hours=self.session_hours)
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_now().isoformat(),))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (_token_hash(token), row["id"], expires.isoformat()),
            )
            user = self._user(conn, row)
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)
        return user, token

    def user_for(self, token: str) -> User | None:
        if not token:
            return None
        with self.appdb.connect() as conn:
            row = conn.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1",
                (_token_hash(token), _now().isoformat()),
            ).fetchone()
            return self._user(conn, row) if row else None

    def logout(self, token: str) -> None:
        with self.appdb.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    def _fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.monotonic())

    def _locked(self, key: str, attempts: int = 5, window_s: float = 300.0) -> bool:
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if time.monotonic() - t < window_s]
            self._failures[key] = recent
            return len(recent) >= attempts


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
