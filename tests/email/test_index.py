from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.email.fakes import DAY, LISTED, OTHER, FakeIndex
from ypka.email.index import IndexChanged, read


@pytest.fixture
def index(tmp_path: Path) -> FakeIndex:
    return FakeIndex(tmp_path / "Envelope Index")


def test_reads_received_and_sent_mail_of_a_listed_account(index: FakeIndex) -> None:
    index.add(11, DAY, inbox=True)
    index.add(12, 2 * DAY, sent=True, refs=(11,))
    got = read(index.path, [LISTED])
    assert [(m.message_id, m.sent, m.inbox) for m in got] == [(11, False, True), (12, True, False)]
    assert got[1].refs == frozenset({11})


def test_other_accounts_and_local_stores_are_never_read(index: FakeIndex) -> None:
    index.add(11, DAY, account=OTHER)
    index.add(12, DAY, account="local", box="Old")
    assert read(index.path, [LISTED]) == []


def test_an_empty_allowlist_reads_nothing(index: FakeIndex) -> None:
    index.add(11, DAY)
    assert read(index.path, []) == []


def test_a_local_store_cannot_be_listed(index: FakeIndex) -> None:
    index.add(11, DAY, account="local", box="Old")
    with pytest.raises(IndexChanged):
        read(index.path, ["ON-THIS-MAC"])


def test_an_account_without_the_expected_mailboxes_is_refused(index: FakeIndex) -> None:
    index.box("imap://ACCOUNT-3/INBOX", ("ACCOUNT-3", "INBOX"))
    with pytest.raises(IndexChanged):
        read(index.path, ["ACCOUNT-3"])


def test_deleted_and_undated_rows_are_left_out(index: FakeIndex) -> None:
    index.add(11, DAY, deleted=1)
    index.add(12, 0)
    assert read(index.path, [LISTED]) == []


def test_a_message_in_two_accounts_is_read_once(index: FakeIndex) -> None:
    index.add(11, 2 * DAY)
    index.add(11, DAY, account=OTHER)
    got = read(index.path, [LISTED, OTHER])
    assert [m.at for m in got] == [DAY]


def test_a_missing_column_stops_the_reader(index: FakeIndex) -> None:
    index.db.execute("ALTER TABLE messages DROP COLUMN list_id_hash")
    with pytest.raises(IndexChanged, match="messages"):
        read(index.path, [LISTED])


def test_the_index_is_opened_read_only(index: FakeIndex, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real = sqlite3.connect

    def spy(target: str, **kwargs: object) -> sqlite3.Connection:
        opened.append(target)
        return real(target, uri=True)

    monkeypatch.setattr("ypka.email.index.sqlite3.connect", spy)
    before = index.path.read_bytes()
    read(index.path, [LISTED])
    assert opened[0].endswith("?mode=ro")
    assert index.path.read_bytes() == before


def test_a_missing_file_is_not_created(tmp_path: Path) -> None:
    with pytest.raises(IndexChanged):
        read(tmp_path / "none", [LISTED])
    assert not (tmp_path / "none").exists()


def test_a_message_never_shows_its_text_when_printed(index: FakeIndex) -> None:
    index.add(11, DAY, sender="ann@example.com", subject="Salary")
    shown = repr(read(index.path, [LISTED]))
    assert "ann" not in shown
    assert "Salary" not in shown


def test_what_either_copy_of_a_message_says_is_kept(index: FakeIndex) -> None:
    index.add(12, DAY, account=OTHER, inbox=True)
    index.add(12, DAY + 1, sent=True, refs=(11,), flags=4)
    (got,) = read(index.path, [LISTED, OTHER])
    assert (got.at, got.sent, got.inbox, got.answered) == (DAY, True, True, True)
    assert got.refs == frozenset({11})


def test_every_listed_account_needs_its_own_sent_mailbox(index: FakeIndex) -> None:
    index.box("imap://ACCOUNT-3/%5BGmail%5D/All%20Mail", ("ACCOUNT-3", "all"))
    index.box("imap://ACCOUNT-3/INBOX", ("ACCOUNT-3", "INBOX"))
    index.box("imap://ACCOUNT-3/Old/Sent%20Mail", ("ACCOUNT-3", "nested"))
    with pytest.raises(IndexChanged):
        read(index.path, [LISTED, "ACCOUNT-3"])


def test_drafts_and_mail_without_an_id_are_left_out(index: FakeIndex) -> None:
    index.add(11, DAY, draft=True)
    index.add(0, DAY)
    assert read(index.path, [LISTED]) == []


def test_an_unlabelled_copy_of_the_owners_mail_is_not_received_mail(index: FakeIndex) -> None:
    """Mail.app can leave one in all mail, already read, under another id than the sent one."""
    index.add(11, DAY, sent=True, sender="Me@example.invalid")
    index.add(12, DAY, sender="me@example.invalid", read=1)
    index.add(13, DAY, sender="friend@example.invalid")
    assert [(m.message_id, m.sent) for m in read(index.path, [LISTED])] == [(11, True), (13, False)]


def test_mail_from_the_owners_other_account_is_not_received_mail(index: FakeIndex) -> None:
    """The arriving copy can be in the index before the sent one."""
    index.add(11, DAY, account=OTHER, sent=True, sender="me@other.invalid")
    index.add(12, DAY, inbox=True, sender="me@other.invalid")
    assert [m.message_id for m in read(index.path, [LISTED, OTHER])] == [11]
    assert [m.message_id for m in read(index.path, [LISTED])] == [12]


def test_an_address_the_owner_hardly_sends_from_is_not_theirs(index: FakeIndex) -> None:
    """Such as someone else's mail that was filed as sent."""
    for n in range(200):
        index.add(100 + n, DAY, sent=True, sender="me@example.invalid")
    index.add(11, DAY, sent=True, sender="friend@example.invalid")
    index.add(12, DAY, sender="friend@example.invalid")
    assert 12 in {m.message_id for m in read(index.path, [LISTED])}
