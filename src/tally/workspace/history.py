"""Conversations, audit log and saved questions of one connection, in the application database (kept across restarts).

Who is asking comes from `acting_as()` (set by the API around each call): everyone sees only their own conversations;
the audit log shows an administrator every question, a user only theirs. Saved questions are shared per database.
Turns keep a short result preview (for follow-up questions), like the PostgreSQL store does. A user rates the
answers of their own turns (👍 / 👎, with a word); the administrators see the 👎 of every user, to turn them into test
questions.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from tally.agent.store import AuditRecord, SavedQuestion, TurnRecord
from tally.workspace.appdb import AppDatabase

HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id             TEXT PRIMARY KEY,
    connection_id  TEXT NOT NULL,
    username       TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_owner_idx ON conversations (connection_id, username, created_at);
CREATE TABLE IF NOT EXISTS turns (
    id               TEXT PRIMARY KEY,
    conversation_id  TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    record           TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_conversation_idx ON turns (conversation_id, created_at);
CREATE TABLE IF NOT EXISTS audit_log (
    id             INTEGER PRIMARY KEY,
    connection_id  TEXT NOT NULL,
    username       TEXT NOT NULL DEFAULT '',
    ts             TEXT NOT NULL,
    record         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_connection_idx ON audit_log (connection_id, id);
CREATE TABLE IF NOT EXISTS saved_questions (
    id             INTEGER PRIMARY KEY,
    connection_id  TEXT NOT NULL,
    question       TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    category       TEXT NOT NULL DEFAULT '',
    UNIQUE (connection_id, question)
);
CREATE TABLE IF NOT EXISTS feedback (
    turn_id        TEXT PRIMARY KEY REFERENCES turns (id) ON DELETE CASCADE,
    connection_id  TEXT NOT NULL,
    username       TEXT NOT NULL DEFAULT '',
    rating         INTEGER NOT NULL CHECK (rating IN (-1, 1)),
    comment        TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_connection_idx ON feedback (connection_id, rating, created_at);
"""


@dataclass(frozen=True)
class Actor:
    """Who is acting: the user name that owns conversations and appears in the audit log."""

    username: str
    is_admin: bool = False


SYSTEM = Actor("", is_admin=True)
_ACTOR: contextvars.ContextVar[Actor] = contextvars.ContextVar("tally_actor", default=SYSTEM)


@contextmanager
def acting_as(actor: Actor) -> Iterator[None]:
    """Run a block on behalf of a user (the stores read the actor from a context variable).

    Args:
        actor: The user.

    Yields:
        Nothing; the actor is reset afterwards.
    """
    token = _ACTOR.set(actor)
    try:
        yield
    finally:
        _ACTOR.reset(token)


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


class SqliteStore:
    """A :class:`~tally.agent.store.Store` in the application database, for one connection.

    Each user sees only their conversations; the audit log shows everything to administrators.

    Args:
        appdb: The application database.
        connection_id: The database the conversations are about.
    """

    def __init__(self, appdb: AppDatabase, connection_id: str) -> None:
        self.appdb = appdb
        self.connection_id = connection_id
        with appdb.connect() as conn:
            conn.executescript(HISTORY_SCHEMA)

    # ---- conversations -------------------------------------------------------------------------------------------
    def new_conversation(self, title: str = "") -> str:
        """See :meth:`tally.agent.store.Store.new_conversation`."""
        conversation_id = uuid.uuid4().hex
        with self.appdb.connect() as conn:
            conn.execute(
                "INSERT INTO conversations (id, connection_id, username, title, created_at) VALUES (?, ?, ?, ?, ?)",
                (conversation_id, self.connection_id, _ACTOR.get().username, title, _now()),
            )
        return conversation_id

    def owns(self, conversation_id: str) -> bool:
        """The conversation exists in this database and belongs to the current user."""
        with self.appdb.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ? AND connection_id = ? AND username = ?",
                (conversation_id, self.connection_id, _ACTOR.get().username),
            ).fetchone()
        return row is not None

    def turns(self, conversation_id: str) -> list[TurnRecord]:
        """See :meth:`tally.agent.store.Store.turns`."""
        if not self.owns(conversation_id):
            return []
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT record FROM turns WHERE conversation_id = ? ORDER BY created_at, rowid", (conversation_id,)
            ).fetchall()
        return [_turn(json.loads(r["record"])) for r in rows]

    def add_turn(self, turn: TurnRecord) -> None:
        """See :meth:`tally.agent.store.Store.add_turn`.

        Raises:
            PermissionError: The conversation belongs to someone else or to another database.
        """
        actor = _ACTOR.get()
        with self.appdb.connect() as conn:
            owner = conn.execute(
                "SELECT username, connection_id FROM conversations WHERE id = ?", (turn.conversation_id,)
            ).fetchone()
            if owner is None:
                conn.execute(
                    "INSERT INTO conversations (id, connection_id, username, title, created_at) VALUES (?, ?, ?, ?, ?)",
                    (turn.conversation_id, self.connection_id, actor.username, turn.question[:200], _now()),
                )
            elif owner["username"] != actor.username or owner["connection_id"] != self.connection_id:
                raise PermissionError("this conversation belongs to someone else")
            conn.execute(
                "UPDATE conversations SET title = ? WHERE id = ? AND title = ''",
                (turn.question[:200], turn.conversation_id),
            )
            conn.execute(
                "INSERT INTO turns (id, conversation_id, record, created_at) VALUES (?, ?, ?, ?)",
                (turn.id, turn.conversation_id, json.dumps(turn.to_dict(), default=str), turn.created_at.isoformat()),
            )

    def conversations(self, limit: int = 50) -> list[dict[str, Any]]:
        """The current user's conversations on this database, most recently active first."""
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT c.id, c.title, c.created_at, COUNT(t.id) AS turns,"
                " COALESCE(MAX(t.created_at), c.created_at) AS last_at"
                " FROM conversations c LEFT JOIN turns t ON t.conversation_id = c.id"
                " WHERE c.connection_id = ? AND c.username = ? GROUP BY c.id HAVING COUNT(t.id) > 0"
                " ORDER BY last_at DESC LIMIT ?",
                (self.connection_id, _ACTOR.get().username, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_title(self, conversation_id: str, title: str) -> None:
        """The title the model wrote in the background (no owner check: called by the agent for its own turn)."""
        with self.appdb.connect() as conn:
            conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (title[:200], conversation_id))

    def rename(self, conversation_id: str, title: str) -> bool:
        """Rename one of the current user's conversations.

        Args:
            conversation_id: The conversation.
            title: New title.

        Returns:
            False for an empty title or a conversation the user does not own.
        """
        if not self.owns(conversation_id) or not title.strip():
            return False
        self.set_title(conversation_id, " ".join(title.split()))
        return True

    def delete_conversation(self, conversation_id: str) -> bool:
        """Delete one of the current user's conversations and its turns.

        Args:
            conversation_id: The conversation.

        Returns:
            False for a conversation the user does not own.
        """
        if not self.owns(conversation_id):
            return False
        with self.appdb.connect() as conn:
            conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        return True

    # ---- feedback ------------------------------------------------------------------------------------------------
    def rate(self, turn_id: str, rating: int, comment: str = "") -> bool:
        """Rate the answer of one of the current user's turns.

        Args:
            turn_id: The turn.
            rating: 1 (right), -1 (wrong) or 0 (no rating any more).
            comment: What was wrong, in the user's words.

        Returns:
            False for a turn the user does not own.
        """
        actor = _ACTOR.get()
        with self.appdb.connect() as conn:
            owned = conn.execute(
                "SELECT 1 FROM turns t JOIN conversations c ON c.id = t.conversation_id"
                " WHERE t.id = ? AND c.connection_id = ? AND c.username = ?",
                (turn_id, self.connection_id, actor.username),
            ).fetchone()
            if owned is None:
                return False
            if rating == 0:
                conn.execute("DELETE FROM feedback WHERE turn_id = ?", (turn_id,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO feedback (turn_id, connection_id, username, rating, comment, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (turn_id, self.connection_id, actor.username, rating, comment.strip()[:1000], _now()),
                )
        return True

    def ratings(self, conversation_id: str) -> dict[str, dict[str, Any]]:
        """The current user's ratings in one of their conversations, by turn."""
        if not self.owns(conversation_id):
            return {}
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT f.turn_id, f.rating, f.comment FROM feedback f JOIN turns t ON t.id = f.turn_id"
                " WHERE t.conversation_id = ?",
                (conversation_id,),
            ).fetchall()
        return {r["turn_id"]: {"rating": r["rating"], "comment": r["comment"]} for r in rows}

    def reported(self, limit: int = 100) -> list[dict[str, Any]]:
        """Answers rated wrong on this database, by every user, newest first (for the administrators).

        Returns:
            Turn id, who, when, their comment, and the question, SQL and answer they rated.
        """
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT f.turn_id, f.username, f.comment, f.created_at, t.record FROM feedback f"
                " JOIN turns t ON t.id = f.turn_id WHERE f.connection_id = ? AND f.rating = -1"
                " ORDER BY f.created_at DESC LIMIT ?",
                (self.connection_id, limit),
            ).fetchall()
        reported = []
        for row in rows:
            record = json.loads(row["record"])
            reported.append({
                "turn_id": row["turn_id"], "username": row["username"], "comment": row["comment"],
                "created_at": row["created_at"], "question": record.get("question", ""), "sql": record.get("sql", ""),
                "answer": record.get("answer", ""),
            })  # fmt: skip
        return reported

    def dismiss(self, turn_id: str) -> bool:
        """Remove a rating from the administrators' list (handled)."""
        with self.appdb.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM feedback WHERE turn_id = ? AND connection_id = ?", (turn_id, self.connection_id)
            )
        return cursor.rowcount > 0

    # ---- audit ---------------------------------------------------------------------------------------------------
    def audit(self, record: AuditRecord) -> None:
        """See :meth:`tally.agent.store.Store.audit`."""
        with self.appdb.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO audit_log (connection_id, username, ts, record) VALUES (?, ?, ?, ?)",
                (
                    self.connection_id,
                    _ACTOR.get().username,
                    record.ts.isoformat(),
                    json.dumps(record.to_dict(), default=str),
                ),
            )
            record.id = int(cursor.lastrowid or 0)

    def audit_log(self, limit: int = 200) -> list[AuditRecord]:
        """See :meth:`tally.agent.store.Store.audit_log` (a user sees only their own records)."""
        actor = _ACTOR.get()
        query = "SELECT id, username, record FROM audit_log WHERE connection_id = ?"
        params: list[Any] = [self.connection_id]
        if not actor.is_admin:
            query += " AND username = ?"
            params.append(actor.username)
        with self.appdb.connect() as conn:
            rows = conn.execute(query + " ORDER BY id DESC LIMIT ?", [*params, limit]).fetchall()
        records = []
        for row in rows:
            data = json.loads(row["record"])
            data["id"] = row["id"]
            data["ts"] = dt.datetime.fromisoformat(data["ts"])
            records.append(AuditRecord(**data))
        return records

    def audit_users(self, limit: int = 200) -> dict[int, str]:
        """Who asked each audited question (for the administrators' view)."""
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT id, username FROM audit_log WHERE connection_id = ? ORDER BY id DESC LIMIT ?",
                (self.connection_id, limit),
            ).fetchall()
        return {int(r["id"]): r["username"] for r in rows}

    # ---- saved questions -----------------------------------------------------------------------------------------
    def saved(self) -> list[SavedQuestion]:
        """See :meth:`tally.agent.store.Store.saved`."""
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT id, question, description, category FROM saved_questions WHERE connection_id = ? ORDER BY id",
                (self.connection_id,),
            ).fetchall()
        return [SavedQuestion(**dict(r)) for r in rows]

    def add_saved(self, question: SavedQuestion) -> SavedQuestion:
        """See :meth:`tally.agent.store.Store.add_saved`."""
        with self.appdb.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO saved_questions (connection_id, question, description, category)"
                " VALUES (?, ?, ?, ?)",
                (self.connection_id, question.question, question.description, question.category),
            )
            row = conn.execute(
                "SELECT id, question, description, category FROM saved_questions"
                " WHERE connection_id = ? AND question = ?",
                (self.connection_id, question.question),
            ).fetchone()
        return SavedQuestion(**dict(row))

    def delete_saved(self, saved_id: int) -> bool:
        """See :meth:`tally.agent.store.Store.delete_saved`."""
        with self.appdb.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM saved_questions WHERE id = ? AND connection_id = ?", (saved_id, self.connection_id)
            )
        return cursor.rowcount > 0


def _turn(data: dict[str, Any]) -> TurnRecord:
    data["created_at"] = dt.datetime.fromisoformat(data["created_at"])
    return TurnRecord(**data)
