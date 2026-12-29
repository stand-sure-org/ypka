"""The recorder on an invented index: each change once, with its time, and nothing readable."""

from __future__ import annotations

import sqlite3
import stat
from pathlib import Path

import pytest

from tests.email.fakes import DAY, LISTED, OTHER, FakeIndex
from ypka.email import index, snapshots

NOW = 1_700_000_000
LOOK = 300
TRASH = "imap://ACCOUNT-1/%5BGmail%5D/Trash"


class Recorder:
    def __init__(self, directory: Path) -> None:
        self.fake = FakeIndex(directory / "index")
        self.directory = directory / "email"
        self.now = NOW

    def look(self, *accounts: str) -> dict[str, int]:
        self.now += LOOK
        listed = accounts or (LISTED, OTHER)
        return dict(snapshots.take(self.directory, self.fake.path, listed, now=self.now))

    def set(self, message_id: int, **columns: int) -> None:
        for name, value in columns.items():
            self.fake.db.execute(
                f"UPDATE messages SET {name} = ? WHERE message_id = ?",  # noqa: S608 - fixed names
                (value, message_id),
            )
        self.fake.db.commit()

    def rows(self, sql: str) -> list[tuple]:
        db = sqlite3.connect(self.directory / "snapshots.db")
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def changes(self) -> list[tuple]:
        return self.rows("SELECT fact, value, seen - after, together FROM change ORDER BY fact")


@pytest.fixture
def rec(tmp_path: Path) -> Recorder:
    return Recorder(tmp_path)


def test_a_change_is_saved_once_with_the_two_looks_around_it(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY, inbox=True)
    assert rec.look() == {"watched": 1, "new": 1, "changes": 0}
    rec.set(1, read=1)
    assert rec.look()["changes"] == 1
    assert rec.look()["changes"] == 0
    assert rec.changes() == [("read", 1, LOOK, 1)]


@pytest.mark.parametrize(("column", "fact"), [("flagged", "flagged"), ("flags", "answered")])
def test_marks_are_followed(rec: Recorder, column: str, fact: str) -> None:
    rec.fake.add(1, NOW - DAY)
    rec.look()
    rec.set(1, **{column: index.ANSWERED if column == "flags" else 1})
    rec.look()
    assert rec.changes() == [(fact, 1, LOOK, 1)]


def test_a_reply_is_seen(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY)
    rec.look()
    rec.fake.add(2, NOW, sent=True, refs=(1,))
    assert rec.look() == {"watched": 1, "new": 0, "changes": 1}
    assert rec.changes() == [("replied", 1, LOOK, 1)]


def test_archived_is_out_of_the_inbox_and_still_there(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY, inbox=True)
    rec.look()
    rec.fake.db.execute("UPDATE labels SET mailbox_id = 0")
    rec.fake.db.commit()
    rec.look()
    assert rec.changes() == [("inbox", 0, LOOK, 1)]


@pytest.mark.parametrize("kept", [True, False])
def test_trashed_or_vanished_mail_keeps_what_was_seen_before(rec: Recorder, kept: bool) -> None:
    rec.fake.add(1, NOW - DAY, inbox=True)
    rec.fake.add(2, NOW - DAY)
    rec.set(1, read=1)
    trash = rec.fake.box(TRASH, (LISTED, "Trash"))
    rec.look()
    rec.set(1, **({"mailbox": trash} if kept else {"deleted": 1}))
    rec.look()
    gone = [("inbox", 0, LOOK, 1), ("there", 0, LOOK, 1)]
    assert rec.changes() == gone + ([("trash", 1, LOOK, 1)] if kept else [])
    assert len(rec.rows("SELECT features FROM message")) == 2  # still there to learn from


def test_trashed_then_forgotten_is_still_trashed_until_it_is_back(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY)
    rec.fake.add(2, NOW - DAY)
    all_mail = rec.fake.db.execute("SELECT mailbox FROM messages").fetchone()[0]
    rec.look()
    rec.set(1, mailbox=rec.fake.box(TRASH, (LISTED, "Trash")))
    rec.look()
    rec.set(1, deleted=1)
    assert rec.look()["changes"] == 0
    rec.set(1, deleted=0, mailbox=all_mail)
    rec.look()
    assert rec.rows("SELECT fact, value FROM change ORDER BY seen, fact") == [
        ("there", 0), ("trash", 1), ("there", 1), ("trash", 0),
    ]  # fmt: skip


def test_changes_made_together_are_counted(rec: Recorder) -> None:
    for number in range(1, 13):
        rec.fake.add(number, NOW - DAY)
    rec.look()
    for number in range(1, 12):
        rec.set(number, read=1)
    rec.set(12, flagged=1)
    rec.look()
    assert set(rec.changes()) == {("read", 1, LOOK, 11), ("flagged", 1, LOOK, 1)}


def test_features_are_those_of_the_first_look(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY)
    rec.look()
    before = rec.rows("SELECT features, first_state FROM message")
    rec.set(1, read=1, flagged=1)
    rec.fake.add(2, NOW, sent=True, refs=(1,), thread=1)
    rec.look()
    assert rec.rows("SELECT features, first_state FROM message") == before


def test_old_mail_is_no_longer_watched_but_its_changes_stay(rec: Recorder) -> None:
    rec.fake.add(1, NOW - 59 * DAY)
    rec.fake.add(2, NOW - DAY)
    rec.look()
    rec.set(1, read=1)
    rec.look()
    rec.now += 2 * DAY
    rec.set(1, flagged=1)
    assert rec.look() == {"watched": 1, "new": 0, "changes": 0}
    assert rec.changes() == [("read", 1, LOOK, 1)]


def test_an_empty_index_or_no_list_saves_nothing(rec: Recorder) -> None:
    with pytest.raises(snapshots.Refused):
        rec.look()
    rec.fake.add(1, NOW - DAY)
    with pytest.raises(snapshots.Refused):
        snapshots.take(rec.directory, rec.fake.path, [], now=NOW)
    assert not (rec.directory / "snapshots.db").exists()


def test_status_counts_and_creates_nothing(rec: Recorder) -> None:
    assert snapshots.status(rec.directory) == {"looks": 0}
    assert not rec.directory.exists()
    rec.fake.add(1, NOW - DAY)
    rec.look(LISTED, OTHER, LISTED)
    assert snapshots.status(rec.directory)["messages"] == 1


def test_an_account_that_is_not_listed_is_not_recorded(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY)
    rec.fake.add(2, NOW - DAY, account=OTHER)
    assert rec.look(LISTED)["watched"] == 1


def test_the_index_is_not_changed_and_the_store_names_nothing(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY, sender="ann@secret.example", subject="hidden plan", inbox=True)
    before = rec.fake.path.read_bytes()
    rec.look()
    assert rec.fake.path.read_bytes() == before
    store = rec.directory / "snapshots.db"
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    for private in (b"secret", b"ann", b"hidden", b"plan", LISTED.encode()):
        assert private not in store.read_bytes()


def test_an_error_is_told_by_its_type_only(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def fail(*_: object) -> None:
        raise ValueError("hidden plan from ann@secret.example")

    rec.directory.mkdir()
    (rec.directory / "accounts").write_text(LISTED)
    monkeypatch.setattr(snapshots, "default_dir", lambda: rec.directory.parent / "digest")
    monkeypatch.setattr(snapshots.index, "default_path", lambda: rec.fake.path)
    monkeypatch.setattr(snapshots.index, "read_with_aside", fail)
    assert snapshots.main(["take"]) == 1
    printed = "".join(capsys.readouterr())
    assert "ValueError" in printed
    assert "secret" not in printed


def test_mail_between_the_owners_accounts_is_never_recorded(rec: Recorder) -> None:
    rec.fake.add(1, NOW - DAY, account=OTHER, sent=True, sender="me@other.invalid")
    rec.fake.add(2, NOW, inbox=True, sender="me@other.invalid")
    rec.fake.add(3, NOW, inbox=True, sender="friend@example.invalid")
    assert rec.look()["watched"] == 1
    rec.fake.add(2, NOW, account=OTHER, sent=True, sender="me@other.invalid")
    assert rec.look() == {"watched": 1, "new": 0, "changes": 0}
