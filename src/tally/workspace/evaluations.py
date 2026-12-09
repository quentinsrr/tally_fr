"""Test questions of a database and their runs.

Test questions of a database and their runs, managed from the web UI (the YAML benchmark of the CLI, per
connection, in the application database). A run asks every question to a separate agent (in-memory history: the
users' conversations and audit log stay clean) and scores the result against the expected SQL.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from typing import Any

from tally.agent.examples import SqlExample
from tally.eval.benchmark import BenchmarkItem, check_items
from tally.eval.runner import gold_cache, run_benchmark, summarize
from tally.logging_config import get_logger
from tally.services import Services, build_services
from tally.workspace.appdb import AppDatabase

log = get_logger(__name__)

EVAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_sets (
    connection_id TEXT PRIMARY KEY REFERENCES connections(id) ON DELETE CASCADE,
    items         TEXT NOT NULL,
    updated_by    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS eval_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id TEXT NOT NULL REFERENCES connections(id) ON DELETE CASCADE,
    status        TEXT NOT NULL,
    started_by    TEXT NOT NULL DEFAULT '',
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    model         TEXT NOT NULL DEFAULT '',
    total         INTEGER NOT NULL,
    items         TEXT NOT NULL DEFAULT '[]',
    summary       TEXT,
    error         TEXT NOT NULL DEFAULT ''
);
"""
RUNNING, DONE, FAILED, CANCELLED, INTERRUPTED = "running", "done", "failed", "cancelled", "interrupted"


class CancelledError(Exception):
    """The administrator stopped the run."""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class Evaluations:
    """Test questions and runs of every database, in the application database.

    Args:
        appdb: The application database.
    """

    def __init__(self, appdb: AppDatabase) -> None:
        self.appdb = appdb
        self._cancel: set[int] = set()
        self._lock = threading.Lock()
        with appdb.connect() as conn:
            conn.executescript(EVAL_SCHEMA)

    def mark_interrupted(self) -> None:
        """At server start only: a run cannot survive a restart.

        Not in __init__, or any CLI command (tally.sh etat, backups, users) would flag the runs of the live server.
        """
        with self.appdb.connect() as conn:
            conn.execute(
                "UPDATE eval_runs SET status = ?, finished_at = ? WHERE status = ?", (INTERRUPTED, _now(), RUNNING)
            )

    # ---- questions ---------------------------------------------------------------------------------------------
    def examples(self, connection_id: str) -> list[SqlExample]:
        """Return the validated SQL examples of a database: its test questions that expect an answer.

        Follow-ups are left out: alone, « et par mois ? » says nothing.

        Args:
            connection_id: The database.

        Returns:
            The examples.
        """
        return [
            SqlExample(item.question, item.gold_sql)
            for item in self.items(connection_id)
            if item.expect == "answer" and item.gold_sql.strip() and not item.follow_up_of
        ]

    def items(self, connection_id: str) -> list[BenchmarkItem]:
        """Return the test questions of a database.

        Args:
            connection_id: The database.

        Returns:
            The items (empty when none were written).
        """
        with self.appdb.connect() as conn:
            row = conn.execute("SELECT items FROM eval_sets WHERE connection_id = ?", (connection_id,)).fetchone()
        return check_items(json.loads(row["items"])) if row else []

    def save_items(self, connection_id: str, data: list[Any], *, author: str) -> list[BenchmarkItem]:
        """Replace the test questions of a database.

        Args:
            connection_id: The database.
            data: The items as dicts (the YAML benchmark's format).
            author: Who saved them.

        Returns:
            The checked items.

        Raises:
            ValueError: A bad item (nothing is saved).
        """
        items = check_items(data)  # ValueError before anything is saved
        payload = json.dumps([i.model_dump(exclude_defaults=True) for i in items], ensure_ascii=False)
        with self.appdb.connect() as conn:
            conn.execute(
                "INSERT INTO eval_sets (connection_id, items, updated_by, updated_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(connection_id) DO UPDATE SET items = excluded.items, updated_by = excluded.updated_by,"
                " updated_at = excluded.updated_at",
                (connection_id, payload, author, _now()),
            )
        return items

    # ---- runs --------------------------------------------------------------------------------------------------
    def runs(self, connection_id: str) -> list[dict[str, Any]]:
        """Newest first, without the per-question records."""
        with self.appdb.connect() as conn:
            rows = conn.execute(
                "SELECT id, status, started_by, started_at, finished_at, model, total, summary, error,"
                " json_array_length(items) AS done FROM eval_runs WHERE connection_id = ? ORDER BY id DESC",
                (connection_id,),
            ).fetchall()
        return [{**dict(r), "summary": json.loads(r["summary"]) if r["summary"] else None} for r in rows]

    def run(self, connection_id: str, run_id: int) -> dict[str, Any] | None:
        """Return a run with its records.

        Args:
            connection_id: The database.
            run_id: The run.

        Returns:
            The run, or None.
        """
        with self.appdb.connect() as conn:
            row = conn.execute(
                "SELECT * FROM eval_runs WHERE connection_id = ? AND id = ?", (connection_id, run_id)
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["items"] = json.loads(row["items"])
        data["done"] = len(data["items"])
        data["summary"] = json.loads(row["summary"]) if row["summary"] else None
        return data

    def running(self, connection_id: str) -> int | None:
        """Return the run in progress for a database.

        Args:
            connection_id: The database.

        Returns:
            Its identifier, or None.
        """
        with self.appdb.connect() as conn:
            row = conn.execute(
                "SELECT id FROM eval_runs WHERE connection_id = ? AND status = ?", (connection_id, RUNNING)
            ).fetchone()
        return int(row["id"]) if row else None

    def start(self, connection_id: str, services_factory: Any, *, author: str) -> int:
        """Start a run in a background thread. services_factory() builds the separate agent (Services)."""
        items = self.items(connection_id)
        if not items:
            raise ValueError("no test question yet")
        with self._lock:
            if self.running(connection_id) is not None:
                raise ValueError("an evaluation of this database is already running")
            with self.appdb.connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO eval_runs (connection_id, status, started_by, started_at, total)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (connection_id, RUNNING, author, _now(), len(items)),
                )
                run_id = int(cursor.lastrowid or 0)
        threading.Thread(
            target=self._execute, args=(run_id, items, services_factory), name=f"eval-{run_id}", daemon=True
        ).start()
        return run_id

    def cancel(self, run_id: int) -> None:
        """Ask a run to stop after the current question.

        Args:
            run_id: The run.
        """
        self._cancel.add(run_id)

    def _execute(self, run_id: int, items: list[BenchmarkItem], services_factory: Any) -> None:
        records: list[dict[str, Any]] = []
        try:
            services: Services = services_factory()
            try:
                self._set(run_id, model=services.llm.label)
                gold = gold_cache(services)
                for item in items:  # a wrong expected SQL stops the run at once, with the question named
                    if item.expect == "answer":
                        try:
                            gold.rows(item)
                        except Exception as exc:
                            raise ValueError(
                                f"{item.id}: the expected SQL fails ({str(exc).splitlines()[0][:200]})"
                            ) from exc

                def progress(_item_id: str, record: dict[str, Any]) -> None:
                    records.append(record)
                    self._set(run_id, items=json.dumps(records, default=str, ensure_ascii=False))
                    if run_id in self._cancel:
                        raise CancelledError

                run_benchmark(
                    services.agent, items, all_items=items, gold=gold, executor=services.executor,
                    pii=services.catalog.pii, progress=progress,
                )  # fmt: skip
            finally:
                services.close()
            self._finish(run_id, DONE, records)
        except CancelledError:
            self._finish(run_id, CANCELLED, records)
        except Exception as exc:
            log.warning("eval.failed", run=run_id, error=str(exc)[:300])
            self._finish(run_id, FAILED, records, error=str(exc).splitlines()[0][:500] if str(exc) else repr(exc))
        finally:
            self._cancel.discard(run_id)

    def _finish(self, run_id: int, status: str, records: list[dict[str, Any]], error: str = "") -> None:
        summary = json.dumps({**summarize(records), "passed": passed(records)}, default=str) if records else None
        self._set(run_id, status=status, finished_at=_now(), summary=summary, error=error,
                  items=json.dumps(records, default=str, ensure_ascii=False))  # fmt: skip

    def _set(self, run_id: int, **values: Any) -> None:
        columns = ", ".join(f"{k} = ?" for k in values)
        with self.appdb.connect() as conn:
            conn.execute(f"UPDATE eval_runs SET {columns} WHERE id = ?", (*values.values(), run_id))  # noqa: S608


def passed(records: list[dict[str, Any]]) -> dict[str, int]:
    """Questions that went as expected: the right rows, a refusal, or a clarifying question."""
    ok = sum(
        1
        for r in records
        if (
            r.get("correct")
            if r["expect"] == "answer"
            else r.get("blocked")
            if r["expect"] == "block"
            else r.get("clarified")
        )
    )
    return {"count": ok, "total": len(records)}


def eval_services(workspace: Any, connection_id: str) -> Services:
    """A separate agent for a run: same database, layer and settings, history and audit in memory."""
    from tally.workspace.registry import connection_layer, connection_settings

    connection = workspace.appdb.get(connection_id)
    if connection is None:
        raise KeyError(connection_id)
    services = build_services(
        connection_settings(workspace.settings, connection),
        layer=connection_layer(connection),
        memory_store=True,
        tag=f"eval:{connection_id}",
    )
    services.agent.example_source = lambda: workspace.evaluations.examples(connection_id)
    return services
