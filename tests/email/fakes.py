"""An invented Mail.app index: the tables and columns the reader needs, and made-up mail."""

from __future__ import annotations

import sqlite3
from pathlib import Path

LISTED = "ACCOUNT-1"
OTHER = "ACCOUNT-2"
DAY = 86_400

SCHEMA = """
CREATE TABLE mailboxes (ROWID INTEGER PRIMARY KEY, url TEXT NOT NULL);
CREATE TABLE addresses (ROWID INTEGER PRIMARY KEY, address TEXT, comment TEXT);
CREATE TABLE subjects (ROWID INTEGER PRIMARY KEY, subject TEXT);
CREATE TABLE labels (message_id INTEGER, mailbox_id INTEGER);
CREATE TABLE message_references (ROWID INTEGER PRIMARY KEY, message INTEGER, reference INTEGER,
  is_originator INTEGER);
CREATE TABLE messages (ROWID INTEGER PRIMARY KEY, message_id INTEGER NOT NULL,
  mailbox INTEGER NOT NULL, sender INTEGER, subject INTEGER NOT NULL, date_received INTEGER,
  flags INTEGER NOT NULL DEFAULT 0, read INTEGER NOT NULL DEFAULT 0,
  flagged INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
  conversation_id INTEGER NOT NULL DEFAULT 0, list_id_hash INTEGER, unsubscribe_type INTEGER);
"""


class FakeIndex:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self._boxes: dict[tuple[str, str], int] = {}
        for account in (LISTED, OTHER):
            for box in (
                "%5BGmail%5D/All%20Mail",
                "INBOX",
                "%5BGmail%5D/Sent%20Mail",
                "%5BGmail%5D/Drafts",
            ):
                self.box(f"imap://{account}/{box}", (account, box.rpartition("/")[2]))
        self.box("local://ON-THIS-MAC/Old", ("local", "Old"))

    def box(self, url: str, key: tuple[str, str]) -> int:
        cursor = self.db.execute("INSERT INTO mailboxes (url) VALUES (?)", (url,))
        self.db.commit()
        self._boxes[key] = int(cursor.lastrowid or 0)
        return self._boxes[key]

    def add(
        self,
        message_id: int,
        at: int,
        *,
        sender: str | None = None,
        subject: str = "Release plan",
        account: str = LISTED,
        box: str = "All%20Mail",
        inbox: bool = False,
        sent: bool = False,
        draft: bool = False,
        refs: tuple[int, ...] = (),
        thread: int | None = None,
        **columns: int | None,
    ) -> int:
        sender = sender or ("owner@example.com" if sent else "ann@example.com")
        who = self.db.execute("INSERT INTO addresses (address) VALUES (?)", (sender,)).lastrowid
        what = self.db.execute("INSERT INTO subjects (subject) VALUES (?)", (subject,)).lastrowid
        values = {
            "message_id": message_id,
            "mailbox": self._boxes[account, box],
            "sender": who,
            "subject": what,
            "date_received": at,
            "conversation_id": message_id if thread is None else thread,
            "list_id_hash": 0,
            **columns,
        }
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        row = self.db.execute(
            f"INSERT INTO messages ({names}) VALUES ({marks})",  # noqa: S608 - fixed names
            tuple(values.values()),
        ).lastrowid
        for name, on in (("INBOX", inbox), ("Sent%20Mail", sent), ("Drafts", draft)):
            if on:
                self.db.execute(
                    "INSERT INTO labels VALUES (?, ?)", (row, self._boxes[account, name])
                )
        for ref in refs:
            self.db.execute(
                "INSERT INTO message_references (message, reference, is_originator)"
                " VALUES (?, ?, ?)",
                (row, ref, int(ref == refs[0])),
            )
        self.db.commit()
        return int(row or 0)
