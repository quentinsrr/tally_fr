"""Figures of the monitoring screen: how Tally serves its users, day by day, from what is already recorded.

- the audit log (every question of every database: status, duration including the wait for the model);
- the users' ratings (👍 / 👎);
- the model queue's recent calls (memory of the process: wait and run times since the last start).

Nothing here reads result data: counts and durations only.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from typing import Any

from tally.workspace.appdb import AppDatabase
from tally.workspace.history import HISTORY_SCHEMA

REFUSED = ("blocked", "refused")


def percentile(values: list[float], share: float) -> float | None:
    """Nearest-rank percentile (``share`` between 0 and 1), None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(share * len(ordered) + 0.5) - 1))]


def _figures(rows: list[dict[str, Any]]) -> dict[str, Any]:
    durations = [r["duration_ms"] for r in rows if r["status"] == "answered" and r["duration_ms"]]
    return {
        "questions": len(rows),
        "answered": sum(r["status"] == "answered" for r in rows),
        "clarifications": sum(r["status"] == "clarification" for r in rows),
        "refused": sum(r["status"] in REFUSED for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "users": len({r["username"] for r in rows}),
        "p50_ms": percentile(durations, 0.5),
        "p95_ms": percentile(durations, 0.95),
    }


def summary(appdb: AppDatabase, *, days: int = 14, today: dt.date | None = None) -> dict[str, Any]:
    """Questions, outcomes, response times and ratings of the last ``days`` days, all databases together.

    Args:
        appdb: The application database.
        days: Days covered, today included.
        today: The last day (UTC today by default).

    Returns:
        ``totals``, ``days`` (one entry per day, oldest first, empty days included), ``connections`` (busiest first)
        and ``slowest`` (the five slowest answers: question, database, duration).
    """
    last = today or dt.datetime.now(dt.UTC).date()
    first = last - dt.timedelta(days=days - 1)
    bounds = (first.isoformat(), (last + dt.timedelta(days=1)).isoformat())
    with appdb.connect() as conn:
        conn.executescript(HISTORY_SCHEMA)
        audit = conn.execute(
            "SELECT connection_id, username, ts, record FROM audit_log WHERE ts >= ? AND ts < ? ORDER BY id", bounds
        ).fetchall()
        ratings = conn.execute(
            "SELECT rating, created_at FROM feedback WHERE created_at >= ? AND created_at < ?", bounds
        ).fetchall()
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM connections").fetchall()}
    rows = []
    for row in audit:
        record = json.loads(row["record"])
        rows.append({
            "connection": row["connection_id"], "username": row["username"], "day": row["ts"][:10],
            "status": record.get("status", ""), "duration_ms": int(record.get("duration_ms") or 0),
            "question": record.get("question", ""),
        })  # fmt: skip
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_connection: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_day[r["day"]].append(r)
        by_connection[r["connection"]].append(r)
    up: dict[str, int] = defaultdict(int)
    down: dict[str, int] = defaultdict(int)
    for rating in ratings:
        (up if rating["rating"] == 1 else down)[rating["created_at"][:10]] += 1
    span = [(first + dt.timedelta(days=i)).isoformat() for i in range(days)]
    answered = [r for r in rows if r["status"] == "answered"]
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "totals": {**_figures(rows), "thumbs_up": sum(up.values()), "thumbs_down": sum(down.values())},
        "days": [{"day": day, **_figures(by_day[day]), "thumbs_up": up[day], "thumbs_down": down[day]} for day in span],
        "connections": sorted(
            ({"id": cid, "name": names.get(cid, cid), **_figures(list_)} for cid, list_ in by_connection.items()),
            key=lambda c: -c["questions"],
        ),
        "slowest": [
            {
                "question": r["question"],
                "connection": names.get(r["connection"], r["connection"]),
                "duration_ms": r["duration_ms"],
                "day": r["day"],
            }
            for r in sorted(answered, key=lambda r: -r["duration_ms"])[:5]
        ],
    }
