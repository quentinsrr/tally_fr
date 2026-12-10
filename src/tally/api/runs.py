"""Questions in progress, kept by the server so the browser can leave and come back.

A question runs in its own thread whether anyone listens or not. Its events (steps, then the result or the error) are
recorded here: the page that asked streams them live, and a page opened later (reload, another database chosen and
back) lists the asker's questions still running and replays then follows them. A finished question stays a few
minutes, long enough for a page reloaded meanwhile to show its answer; after that it is in the history.

Memory only, one process: a restart of the server loses the list (the questions it was running are lost too).
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

KEEP_FINISHED_SECONDS = 600
"""How long a finished question stays listed."""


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
        }


class Runs:
    """The questions in progress of the process, shared between threads."""

    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    def start(self, *, owner: str, connection: str, thread: str, question: str, conversation_id: str | None) -> Run:
        """Record a new question.

        Args:
            owner: Who asks (empty when accounts are off).
            connection: The database asked.
            thread: The browser's key for the conversation tab.
            question: The question shown.
            conversation_id: The conversation it continues, if any.

        Returns:
            The run.
        """
        run = Run(secrets.token_hex(8), owner, connection, thread, question, conversation_id)
        with self._lock:
            self._prune()
            self._runs[run.id] = run
        return run

    def emit(self, run: Run, event: str, data: Any) -> None:
        """Record an event of a run (``done`` and ``error`` end it).

        Args:
            run: The run.
            event: ``step``, ``done`` or ``error``.
            data: The event's payload.
        """
        with self._lock:
            run.events.append((event, data))
            if event in ("done", "error"):
                run.done, run.finished = True, time.time()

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
