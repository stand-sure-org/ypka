"""The owner's marks from the review pass (D9): ids, verdicts and times, never words, so they may
outlive the pages (DECISION Q4)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ypka.digest.saved import made_ms
from ypka.digest.store import private_db

OK = "ok"
WRONG = "wrong"
FOLLOW = "follow-up"
VERDICTS = (OK, WRONG, FOLLOW)
FILE = "marks.db"


@dataclass(frozen=True, slots=True)
class Score:
    """What DESIGN 6 asks for."""

    marked: int
    wrong: int
    pages: int
    """With at least one mark."""
    missed: int


class Marks:
    def __init__(self, directory: Path) -> None:
        self._db = private_db(directory, FILE)
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS mark (page TEXT NOT NULL, item TEXT NOT NULL,"
                " key TEXT NOT NULL, verdict TEXT NOT NULL, marked_ms INTEGER NOT NULL,"
                " shown_ms INTEGER NOT NULL, PRIMARY KEY (page, item))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS missed (page TEXT PRIMARY KEY, n INTEGER NOT NULL)"
            )

    def set(self, page: str, item: str, key: str, verdict: str, now_ms: int) -> None:
        """One mark for each item on each page. ``key`` says which item it is across pages."""
        if verdict not in VERDICTS:
            raise ValueError("not a verdict")
        shown = made_ms(key.split("/")[0])
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO mark VALUES (?, ?, ?, ?, ?, ?)",
                (page, item, key, verdict, now_ms, shown),
            )

    def clear(self, page: str, item: str) -> None:
        """Takes one mark back. An earlier page's mark on the same item then counts again."""
        with self._db:
            self._db.execute("DELETE FROM mark WHERE page = ? AND item = ?", (page, item))

    def on(self, page: str) -> dict[str, str]:
        return dict(self._db.execute("SELECT item, verdict FROM mark WHERE page = ?", (page,)))

    def latest(self) -> dict[str, str]:
        """By key. In the order they were made, whatever the clock said: a replaced row is new."""
        return dict(self._db.execute("SELECT key, verdict FROM mark ORDER BY rowid"))

    def missed(self, page: str, change: int) -> None:
        """Something important that the page did not have. Only how many: words would be text."""
        with self._db:
            self._db.execute(
                "INSERT INTO missed VALUES (?, max(0, ?))"
                " ON CONFLICT (page) DO UPDATE SET n = max(0, n + ?)",
                (page, change, change),
            )

    def missing(self, page: str) -> int:
        row = self._db.execute("SELECT n FROM missed WHERE page = ?", (page,)).fetchone()
        return row[0] if row else 0

    def score(self) -> Score:
        marked, wrong, pages = self._db.execute(
            "SELECT count(*), coalesce(sum(verdict = ?), 0), count(DISTINCT page) FROM mark",
            (WRONG,),
        ).fetchone()
        [missed] = self._db.execute("SELECT coalesce(sum(n), 0) FROM missed").fetchone()
        return Score(marked, wrong, pages, missed)

    def close(self) -> None:
        self._db.close()


def latest(directory: Path) -> dict[str, str] | None:
    """By key. None when there are marks that cannot be read."""
    if not (directory / FILE).exists():
        return {}
    try:
        marks = Marks(directory)
        try:
            return marks.latest()
        finally:
            marks.close()
    except (sqlite3.Error, OSError):
        return None
