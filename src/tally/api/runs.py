"""Questions in progress, kept by the server so the browser can leave and come back.

A question runs in its own thread whether anyone listens or not. Its events (steps, then the result or the error) are
recorded here: the page that asked streams them live, and a page opened later (reload, another database chosen and
back) lists the asker's questions still running and replays then follows them. A finished question stays a few
minutes, long enough for a page reloaded meanwhile to show its answer; after that it is in the history.

The list lives in memory (one process). With the application database, each question is also written down until it
ends (table ``pending_questions``): a server stopped mid-question finds it at the next start and asks it again, under
the same id, so a page that reattaches gets the answer.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from tally.llm.gpu_queue import Cancelled

if TYPE_CHECKING:
    from tally.workspace.appdb import AppDatabase

MAX_RUNNING_PER_USER = 5
"""Questions one user may have running at once (the browser sends 3 at most): the others' turn in the model queue."""

KEEP_FINISHED_SECONDS = 600
"""How long a finished question stays listed."""

JOURNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_questions (
    id              TEXT PRIMARY KEY,
    owner           TEXT NOT NULL,
    connection      TEXT NOT NULL,
    thread          TEXT NOT NULL,
    question        TEXT NOT NULL,
    conversation_id TEXT,
    request         TEXT NOT NULL,
    started         REAL NOT NULL
);
"""


@dataclass
class Run:
    """One question being answered, and what it emitted so far."""

    id: str
    owner: str
    connection: str
    thread: str
    """The browser's key for the conversation tab, so a reloaded page puts the question back in the same place."""
    question: str
    conversation_id: str | None
    events: list[tuple[str, Any]] = field(default_factory=list)
    done: bool = False
    started: float = field(default_factory=time.time)
    finished: float | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    """Set by the asker: the question leaves the model queue, or ends at its next step."""

    def summary(self) -> dict[str, Any]:
        """Return the run without its events, for the list."""
        return {
            "id": self.id,
            "connection": self.connection,
            "thread": self.thread,
            "question": self.question,
            "conversation_id": self.conversation_id,
            "done": self.done,
            "started": self.started,
            "stopping": self.stop.is_set() and not self.done,
        }


class Runs:
    """The questions in progress of the process, shared between threads.

    Args:
        journal: The application database, to keep the questions across a restart (None: memory only).
    """

    def __init__(self, journal: AppDatabase | None = None) -> None:
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self._journal: AppDatabase | None = None
        if journal is not None:
            self.attach(journal)

    def attach(self, journal: AppDatabase) -> None:
        """Write the questions down in the application database from now on.

        Args:
            journal: The application database.
        """
        with journal.connect() as conn:
            conn.executescript(JOURNAL_SCHEMA)
        self._journal = journal

    def start(
        self,
        *,
        owner: str,
        connection: str,
        thread: str,
        question: str,
        conversation_id: str | None,
        request: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> Run:
        """Record a new question (and write it down until it ends).

        Args:
            owner: Who asks (empty when accounts are off).
            connection: The database asked.
            thread: The browser's key for the conversation tab.
            question: The question shown.
            conversation_id: The conversation it continues, if any.
            request: The request as sent, to ask it again after a restart.
            run_id: The id to keep (a question asked again after a restart), a new one by default.

        Returns:
            The run.
        """
        run = Run(run_id or secrets.token_hex(8), owner, connection, thread, question, conversation_id)
        with self._lock:
            self._prune()
            self._runs[run.id] = run
        if self._journal is not None:
            with self._journal.connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO pending_questions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (run.id, owner, connection, thread, question, conversation_id, json.dumps(request or {}),
                     run.started),
                )  # fmt: skip
        return run

    def leftovers(self) -> list[dict[str, Any]]:
        """Questions written down by an earlier server and never finished, oldest first.

        Returns:
            Their records (``request`` decoded).
        """
        if self._journal is None:
            return []
        with self._journal.connect() as conn:
            rows = conn.execute("SELECT * FROM pending_questions ORDER BY started").fetchall()
        return [{**dict(r), "request": json.loads(r["request"])} for r in rows]

    def drop(self, run_id: str) -> None:
        """Forget a written-down question (it ended, or cannot be asked again)."""
        if self._journal is not None:
            with self._journal.connect() as conn:
                conn.execute("DELETE FROM pending_questions WHERE id = ?", (run_id,))

    def emit(self, run: Run, event: str, data: Any) -> None:
        """Record an event of a run (``done`` and ``error`` end it).

        Args:
            run: The run.
            event: ``step``, ``done`` or ``error``.
            data: The event's payload.
        """
        if event == "step" and run.stop.is_set():
            raise Cancelled("stopped by the asker")
        with self._lock:
            run.events.append((event, data))
            ended = event in ("done", "error")
            if ended:
                run.done, run.finished = True, time.time()
        if ended:
            self.drop(run.id)

    def cancel(self, run_id: str, owner: str) -> bool:
        """Stop one of the asker's questions (it is not asked again after a restart).

        Args:
            run_id: The question.
            owner: Who asks.

        Returns:
            Whether the question was found running.
        """
        run = self.get(run_id, owner)
        if run is None or run.done:
            return False
        run.stop.set()
        self.drop(run_id)
        return True

    def mine(self, owner: str) -> list[dict[str, Any]]:
        """Return the asker's questions, oldest first.

        Args:
            owner: Who asks.

        Returns:
            Their summaries.
        """
        with self._lock:
            self._prune()
            return [r.summary() for r in sorted(self._runs.values(), key=lambda r: r.started) if r.owner == owner]

    def running(self, owner: str) -> int:
        """Number of the asker's questions not finished yet."""
        with self._lock:
            return sum(1 for r in self._runs.values() if r.owner == owner and not r.done)

    def get(self, run_id: str, owner: str) -> Run | None:
        """Return one of the asker's runs, None when unknown or someone else's."""
        with self._lock:
            run = self._runs.get(run_id)
        return run if run is not None and run.owner == owner else None

    async def follow(self, run: Run, poll: float = 0.2) -> AsyncIterator[tuple[str, Any]]:
        """Yield the run's events from the first one, then the new ones as they come, until it ends.

        Args:
            run: The run.
            poll: Seconds between two looks for new events.

        Yields:
            ``(event, data)`` pairs.
        """
        sent = 0
        while True:
            with self._lock:
                fresh, done = run.events[sent:], run.done
            for item in fresh:
                yield item
            sent += len(fresh)
            if done and not fresh:
                return
            if not fresh:
                await asyncio.sleep(poll)

    def _prune(self) -> None:
        limit = time.time() - KEEP_FINISHED_SECONDS
        for run_id in [i for i, r in self._runs.items() if r.finished is not None and r.finished < limit]:
            del self._runs[run_id]
