"""Backups of the application database (connections, layers and their versions, accounts, history).

The copy is made with SQLite's online backup API: consistent even while the server writes. The secret key is NOT in
the backup (instance/secret.key or TALLY_SECRET_KEY): keep it separately, without it the saved database passwords
cannot be read.
"""

from __future__ import annotations

import datetime as dt
import shutil
import sqlite3
from pathlib import Path
from typing import Any

KEEP = 30
_PREFIX = "tally-"


def create_backup(database: Path, directory: Path, *, keep: int = KEEP) -> Path:
    """Copy the application database to a dated backup and keep only the latest ones.

    Args:
        database: The SQLite file.
        directory: Backup directory (mode 700).
        keep: Backups kept.

    Returns:
        The new backup.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = directory / f"{_PREFIX}{stamp}.db"
    target.touch(mode=0o600)
    source = sqlite3.connect(database)
    copy = sqlite3.connect(target)
    try:
        with copy:
            source.backup(copy)
    finally:
        copy.close()
        source.close()
    target.chmod(0o600)
    for old in _files(directory)[keep:]:
        old.unlink()
    return target


def list_backups(directory: Path) -> list[dict[str, Any]]:
    """List the backups, newest first.

    Args:
        directory: Backup directory.

    Returns:
        Name, size and date of each.
    """
    return [
        {
            "name": path.name,
            "size": path.stat().st_size,
            "created_at": dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC).isoformat(timespec="seconds"),
        }
        for path in _files(directory)
    ]


def restore_backup(backup: Path, database: Path, directory: Path) -> Path | None:
    """Put a backup in place of the application database (the server must be stopped).

    The current database is backed up first; returns that safety copy.
    """
    check_backup(backup)
    safety = create_backup(database, directory, keep=10_000) if database.exists() else None
    for suffix in ("-wal", "-shm"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)
    shutil.copyfile(backup, database)
    database.chmod(0o600)
    return safety


def check_backup(path: Path) -> None:
    """Check that a file is a readable application database.

    Args:
        path: The file.

    Raises:
        ValueError: Missing or not a valid backup.
    """
    if not path.is_file():
        raise ValueError(f"{path}: no such file")
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError(f"{path}: damaged database")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"{path}: not a Tally database ({exc})") from exc
    if "connections" not in tables:
        raise ValueError(f"{path}: not a Tally database (no connections table)")


def _files(directory: Path) -> list[Path]:
    """Newest first."""
    if not directory.is_dir():
        return []
    return sorted(directory.glob(f"{_PREFIX}*.db"), key=lambda p: p.name, reverse=True)
