"""Events waiting for a digest: an owner-only SQLite file, emptied once the page is written.

SeeSaw drops captured text after 24 hours. This file must not become a longer copy of it, so
rows older than ``KEEP_MS`` go even if no digest was ever written, and deleted text is
overwritten (``secure_delete``).
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HOUR_MS = 3_600_000
KEEP_MS = 48 * HOUR_MS
"""A failed run's events go into the next page; two days is one missed run and some slack."""


class Busy(RuntimeError):
    """Another run holds the lock."""


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    ts_ms: int
    app: str
    title: str
    url: str
    text: str


def default_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "ypka" / "digest"


@contextmanager
def locked(directory: Path) -> Iterator[None]:
    """One run at a time (DESIGN 3)."""
    private_dir(directory)
    fd = os.open(directory / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("another digest run is in progress") from None
        yield
    finally:
        os.close(fd)


class Store:
    def __init__(self, directory: Path) -> None:
        self._db = private_db(directory, "events.db")
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS event (id TEXT PRIMARY KEY, ts_ms INTEGER NOT NULL,"
                " app TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, text TEXT NOT NULL)"
            )
            self._db.execute("CREATE TABLE IF NOT EXISTS problem (text TEXT NOT NULL)")

    def save(self, memo: Mapping[str, Any], payload: Mapping[str, Any] | None) -> None:
        """One committed row per memo id. A repeat changes nothing, except that a payload
        replaces a row that was saved without one."""
        window = (payload or {}).get("window") or {}
        content = (payload or {}).get("content") or {}
        row = (
            memo["id"],
            memo["ts_ms"],
            str(memo.get("app") or "(unknown app)"),
            window.get("title") or "",
            window.get("url") or "",
            content.get("text") or "",
        )
        verb = "INSERT OR IGNORE" if payload is None else "INSERT OR REPLACE"
        with self._db:
            self._db.execute(f"{verb} INTO event VALUES (?, ?, ?, ?, ?, ?)", row)

    def events(self) -> list[Event]:
        rows = self._db.execute("SELECT * FROM event ORDER BY ts_ms, id")
        return [Event(*row) for row in rows]

    def delete(self, ids: list[str]) -> None:
        """The events a written page used; ones that arrived meanwhile stay."""
        with self._db:
            self._db.executemany("DELETE FROM event WHERE id = ?", [(i,) for i in ids])

    def expire(self, now_ms: int) -> int:
        with self._db:
            return self._db.execute(
                "DELETE FROM event WHERE ts_ms < ?", (now_ms - KEEP_MS,)
            ).rowcount

    def report(self, problem: str) -> None:
        """For the next page, which another run may write. Counts only, no captured text."""
        with self._db:
            self._db.execute("INSERT INTO problem VALUES (?)", (problem,))

    def problems(self) -> list[str]:
        return [text for (text,) in self._db.execute("SELECT text FROM problem ORDER BY rowid")]

    def forget_problems(self) -> None:
        """Once a page has said them. No other run adds one meanwhile: there is a lock."""
        with self._db:
            self._db.execute("DELETE FROM problem")

    def close(self) -> None:
        self._db.close()


def private_db(directory: Path, name: str) -> sqlite3.Connection:
    private_dir(directory)
    path = directory / name
    # Made here, not by SQLite, so it is never readable by others, whatever the umask.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)
    db = sqlite3.connect(path)
    db.execute("PRAGMA secure_delete = ON")
    return db


def private_dir(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(directory.stat().st_mode) != 0o700:
        directory.chmod(0o700)
