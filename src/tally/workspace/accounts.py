"""Accounts, sessions and roles.

Accounts of the people who use a shared Tally: administrators manage the databases and the accounts, users ask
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

from tally.logging_config import get_logger
from tally.workspace.appdb import AppDatabase
from tally.workspace.directory import Directory, DirectoryError

log = get_logger(__name__)

ROLES = ("admin", "user")
MIN_PASSWORD = 12
ADMIN = "admin"
INITIAL_ADMIN_PASSWORD = "admin"
"""The first account, as in MedFlow: admin / admin, changed at the first login (nothing else allowed before)."""


class DirectoryUnavailableError(RuntimeError):
    """The organisation's directory does not answer: its people cannot log in for now."""


DIRECTORY = "!directory"
"""Password hash of an account of the organisation's directory: no local password, the directory checks it."""
LOCK_ATTEMPTS = 5
LOCK_SECONDS = 15 * 60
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
    must_change   INTEGER NOT NULL DEFAULT 0,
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
    """Hash a password with scrypt and a random salt.

    Args:
        password: The password.

    Returns:
        ``scrypt$n$r$p$salt$digest`` (hex), never the password itself.
    """
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=64 * 1024 * 1024, **_SCRYPT)
    encoded = [base64.b64encode(x).decode() for x in (salt, digest)]
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${encoded[0]}${encoded[1]}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against a stored hash, in constant time.

    Args:
        password: The password typed.
        stored: The hash from :func:`hash_password`.

    Returns:
        True if it matches.
    """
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
    """Check the password rules (length, not the user name, enough different characters).

    Args:
        password: The new password.
        username: The account's name, which the password must not contain.

    Raises:
        ValueError: With the rule that is not met.
    """
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password: at least {MIN_PASSWORD} characters")
    if password.lower() == INITIAL_ADMIN_PASSWORD or (username and username.lower() in password.lower()):
        raise ValueError("password: must not contain the user name")
    if len(set(password)) < 5:
        raise ValueError("password: too repetitive")


def provisional_password() -> str:
    """Shown once to the administrator who creates or resets the account; to be changed at the first login."""
    return secrets.token_urlsafe(12)


@dataclass
class User:
    """An account: its role, state and the databases it may query."""

    id: int
    username: str
    display_name: str
    role: str
    active: bool
    created_at: str
    connections: list[str] = field(default_factory=list)
    must_change: bool = False
    """Provisional password: the user must choose one before doing anything else."""
    directory: bool = False
    """The organisation's directory checks the password (no password in Tally)."""
    """Databases this user may query (administrators may query all)."""

    @property
    def is_admin(self) -> bool:
        """True for an administrator."""
        return self.role == "admin"

    def can_use(self, connection_id: str) -> bool:
        """Tell whether the account may query a database.

        Args:
            connection_id: The database.

        Returns:
            True for an administrator, or a user the database was given to.
        """
        return self.is_admin or connection_id in self.connections

    def public(self) -> dict[str, Any]:
        """Return what the API may show of the account (never the password hash)."""
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name or self.username,
            "role": self.role,
            "active": self.active,
            "created_at": self.created_at,
            "connections": self.connections,
            "must_change": self.must_change,
            "directory": self.directory,
        }


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Accounts:
    """Accounts, passwords, sessions and login throttling, in the application database.

    Args:
        appdb: The application database.
        session_hours: Lifetime of a session.
    """

    def __init__(self, appdb: AppDatabase, *, session_hours: int = 12, directory: Directory | None = None) -> None:
        self.appdb = appdb
        self.directory = directory
        """The organisation's directory, when people log in with it (accounts created at their first login)."""
        self.session_hours = session_hours
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        with appdb.connect() as conn:
            conn.executescript(ACCOUNTS_SCHEMA)
            if "must_change" not in {r["name"] for r in conn.execute("PRAGMA table_info(users)")}:
                conn.execute("ALTER TABLE users ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")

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
            must_change=bool(row["must_change"]),
            directory=row["password_hash"] == DIRECTORY,
        )

    def users(self) -> list[User]:
        """Return every account, by user name."""
        with self.appdb.connect() as conn:
            return [self._user(conn, r) for r in conn.execute("SELECT * FROM users ORDER BY username")]

    def get(self, user_id: int) -> User | None:
        """Return an account.

        Args:
            user_id: Its identifier.

        Returns:
            The account, or None.
        """
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._user(conn, row) if row else None

    def has_admin(self) -> bool:
        """True if at least one active administrator exists."""
        with self.appdb.connect() as conn:
            return conn.execute("SELECT 1 FROM users WHERE role = 'admin' AND active = 1").fetchone() is not None

    def ensure_admin(self) -> bool:
        """No active administrator (new install): admin / admin, to be changed at the first login. True if done."""
        if self.has_admin():
            return False
        self.reset_admin()
        return True

    def reset_admin(self) -> None:
        """Server-side recovery too (tally users reset-admin): admin / admin, active administrator, unlocked."""
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (ADMIN,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, must_change, created_at)"
                    " VALUES (?, '', 'admin', 1, ?)",
                    (ADMIN, _now().isoformat(timespec="seconds")),
                )
                row = conn.execute("SELECT id FROM users WHERE username = ?", (ADMIN,)).fetchone()
            self._reset(conn, row["id"], INITIAL_ADMIN_PASSWORD, role="admin")
        self._unlock(ADMIN)

    @staticmethod
    def _reset(conn: sqlite3.Connection, user_id: int, password: str, *, role: str | None = None) -> None:
        conn.execute(
            "UPDATE users SET password_hash = ?, must_change = 1, active = 1, role = COALESCE(?, role) WHERE id = ?",
            (hash_password(password), role, user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def reset_password(self, user_id: int) -> str:
        """A new provisional password (returned once), to be changed at the next login; logs out everywhere."""
        user = self.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if user.directory:
            raise ValueError("password: managed by the organisation's directory")
        provisional = provisional_password()
        with self.appdb.connect() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, must_change = 1 WHERE id = ?",
                (hash_password(provisional), user_id),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        self._unlock(user.username)
        return provisional

    def invite(self, username: str, role: str = "user", display_name: str = "") -> tuple[User, str]:
        """A new account with a provisional password (returned once, to give to the person)."""
        provisional = provisional_password()
        return self.create(username, provisional, role, display_name, must_change=True), provisional

    def create(
        self, username: str, password: str | None, role: str = "user", display_name: str = "", *,
        must_change: bool = False,
    ) -> User:  # fmt: skip
        """Create an account.

        Args:
            username: Lower-case name (letters, digits, ``.``, ``-``, ``_``).
            password: Its password; None for a provisional one, to change at the first login.
            role: ``admin`` or ``user``.
            display_name: Name shown in the UI.
            must_change: Ask for a new password at the next login.

        Returns:
            The account.

        Raises:
            ValueError: Bad name, role or password, or the name is taken.
        """
        username = username.strip().lower()
        if not _USERNAME.match(username):
            raise ValueError("user name: 2 to 64 lower-case letters, digits, '.', '-' or '_'")
        if role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        if password is None:
            password, must_change = provisional_password(), True
        elif not must_change:
            check_password_strength(password, username)
        with self.appdb.connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise ValueError(f"user {username!r} already exists")
            cursor = conn.execute(
                "INSERT INTO users (username, display_name, password_hash, role, must_change, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (username, display_name.strip(), hash_password(password), role, int(must_change),
                 _now().isoformat(timespec="seconds")),
            )  # fmt: skip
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
        """Change an account (a None argument leaves that part unchanged).

        Args:
            user_id: The account.
            role: New role.
            active: Enable or disable it.
            display_name: New display name.
            connections: The databases a user may query (replaces the list).

        Returns:
            The updated account.

        Raises:
            KeyError: Unknown account.
            ValueError: Unknown role or database, or the last active administrator would be lost.
        """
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
        """Set a new password chosen by the account's owner (its sessions are closed).

        Args:
            user_id: The account.
            password: The new password.

        Raises:
            KeyError: Unknown account.
            ValueError: The password breaks a rule or is the current one.
        """
        user = self.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if user.directory:
            raise ValueError("password: managed by the organisation's directory")
        check_password_strength(password, user.username)
        if self.check_password(user_id, password):
            raise ValueError("password: the new password must differ from the current one")
        with self.appdb.connect() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, must_change = 0 WHERE id = ?", (hash_password(password), user_id)
            )
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))  # log out everywhere

    def check_password(self, user_id: int, password: str) -> bool:
        """Check an account's current password.

        Args:
            user_id: The account.
            password: The password typed.

        Returns:
            True if it matches.
        """
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        return row is not None and verify_password(password, row["password_hash"])

    def delete(self, user_id: int) -> bool:
        """Delete an account.

        Args:
            user_id: The account.

        Returns:
            True if it existed.

        Raises:
            ValueError: It is the last active administrator.
        """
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
        """(user, session token) or None.

        After 5 failures the name is locked for 15 minutes from the address of the attempts (wrong passwords typed
        elsewhere do not lock the owner out), as in MedFlow.
        """
        username = username.strip().lower()
        keys = [f"{username}|{client}"]
        if any(self._locked(k) for k in keys):
            raise PermissionError("too many failed attempts: try again in 15 minutes")
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if self.directory is not None and (row is None or row["password_hash"] == DIRECTORY):
            row = self._from_directory(username, password, row)
        with self.appdb.connect() as conn:
            if row is not None and row["password_hash"] == DIRECTORY:
                ok = bool(row["active"])  # just checked by the directory
            else:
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

    def _from_directory(self, username: str, password: str, row: sqlite3.Row | None) -> sqlite3.Row | None:
        """Check the password with the directory; create or refresh the account. None: refused.

        Raises:
            DirectoryUnavailableError: The directory cannot be reached (local accounts still log in).
        """
        assert self.directory is not None
        if not _USERNAME.match(username):
            return None
        try:
            person = self.directory.authenticate(username, password)
        except DirectoryError as exc:
            log.error("directory.unavailable", error=str(exc)[:300])
            raise DirectoryUnavailableError("the organisation's directory does not answer: try again later") from exc
        if person is None:
            return None
        with self.appdb.connect() as conn:
            if row is None:
                role = "admin" if person.is_admin else "user"
                conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, role, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (username, person.display_name, DIRECTORY, role, _now().isoformat(timespec="seconds")),
                )
                log.info("directory.account_created", user=username, role=role)
            else:
                conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (person.display_name, row["id"]))
                if person.is_admin is not None:  # the administrators' group decides
                    conn.execute(
                        "UPDATE users SET role = ? WHERE id = ?", ("admin" if person.is_admin else "user", row["id"])
                    )
            fresh: sqlite3.Row | None = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return fresh

    def user_for(self, token: str) -> User | None:
        """Return the account of a session token.

        Args:
            token: The session cookie's value.

        Returns:
            The account, or None for a missing, expired or unknown session, or a disabled account.
        """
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
        """Close a session.

        Args:
            token: The session cookie's value.
        """
        with self.appdb.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    def _fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.monotonic())

    def _unlock(self, username: str) -> None:
        with self._lock:
            for key in [k for k in self._failures if k.startswith(f"{username}|")]:
                self._failures.pop(key)

    def _locked(self, key: str, attempts: int = LOCK_ATTEMPTS, window_s: float = LOCK_SECONDS) -> bool:
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if time.monotonic() - t < window_s]
            self._failures[key] = recent
            return len(recent) >= attempts


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
