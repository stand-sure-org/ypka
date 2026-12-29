from __future__ import annotations

from pathlib import Path

import pytest

from tests.email.fakes import DAY, LISTED, FakeIndex
from ypka.email.features import Builder, load_key
from ypka.email.index import read

KEY = b"k" * 32


def built(index: FakeIndex, message_id: int) -> dict[str, tuple[str, ...]]:
    mail = read(index.path, [LISTED])
    return dict(Builder(mail, KEY).groups(next(m for m in mail if m.message_id == message_id)))


@pytest.fixture
def index(tmp_path: Path) -> FakeIndex:
    return FakeIndex(tmp_path / "Envelope Index")


LATER = (
    "UPDATE messages SET read = 1, flagged = 1, flags = -1 WHERE message_id = 11",
    "UPDATE messages SET flags = 4 WHERE message_id = 11",
    "DELETE FROM labels",
    "INSERT INTO labels SELECT messages.ROWID, mailboxes.ROWID FROM messages, mailboxes"
    " WHERE message_id = 11 AND url LIKE 'imap://ACCOUNT-1/INBOX'",
)


@pytest.mark.parametrize("change", LATER)
def test_later_facts_do_not_change_the_features(index: FakeIndex, change: str) -> None:
    index.add(10, DAY, thread=7)
    index.add(11, 2 * DAY, thread=7, inbox=True)
    before = built(index, 11)
    index.db.execute(change)
    index.db.commit()
    assert built(index, 11) == before


def test_later_mail_in_the_thread_does_not_change_the_features(index: FakeIndex) -> None:
    index.add(11, 2 * DAY, thread=7)
    before = built(index, 11)
    index.add(12, 3 * DAY, thread=7, sent=True, refs=(11,))
    index.add(13, 2 * DAY, thread=7)  # the same second: not known to be earlier
    assert built(index, 11) == before


def test_a_reply_with_a_slower_clock_does_not_leak(index: FakeIndex) -> None:
    index.add(11, 2 * DAY, thread=7)
    before = built(index, 11)
    index.add(12, 2 * DAY - 60, thread=7, sent=True, refs=(11,))
    index.add(13, 2 * DAY - 30, thread=7, refs=(11, 12))
    assert built(index, 11) == before


def test_earlier_mail_in_the_thread_does(index: FakeIndex) -> None:
    index.add(11, 2 * DAY, thread=7)
    alone = built(index, 11)
    index.add(10, DAY, thread=7, sent=True)
    assert built(index, 11)["thread"] != alone["thread"]


def test_nothing_readable_leaves_the_builder(index: FakeIndex) -> None:
    index.add(11, DAY, sender="Ann@Example.com", subject="Re: Salary review")
    groups = built(index, 11)
    shown = repr(groups).lower()
    assert not [w for w in ("ann", "example", "salary", "review") if w in shown]
    assert len(groups["subject"]) == 2  # "re" is a mark of its own


def test_case_does_not_matter_and_the_key_does(index: FakeIndex) -> None:
    index.add(11, DAY, sender="Ann@Example.com", subject="PLAN")
    index.add(12, DAY, sender="ann@example.com", subject="plan")
    mail = read(index.path, [LISTED])
    a, b = (Builder(mail, KEY).groups(m) for m in mail)
    assert (a["sender"], a["subject"]) == (b["sender"], b["subject"])
    assert Builder(mail, b"x" * 32).groups(mail[0])["sender"] != a["sender"]


def test_absent_marks_are_said(index: FakeIndex) -> None:
    index.add(11, DAY)
    index.add(12, DAY, list_id_hash=99, unsubscribe_type=7)
    assert set(built(index, 11)["bulk"]).isdisjoint(built(index, 12)["bulk"])


def test_the_key_is_made_once_and_only_for_the_owner(tmp_path: Path) -> None:
    key = load_key(tmp_path / "email")
    assert len(key) == 32
    assert load_key(tmp_path / "email") == key
    assert (tmp_path / "email" / "key").stat().st_mode & 0o777 == 0o600


def test_a_damaged_key_is_an_error_not_a_new_key(tmp_path: Path) -> None:
    load_key(tmp_path)
    (tmp_path / "key").write_bytes(b"short")
    with pytest.raises(ValueError, match="key"):
        load_key(tmp_path)


@pytest.mark.parametrize("none", [0, -1])
def test_mail_in_no_thread_has_nothing_before_it(index: FakeIndex, none: int) -> None:
    index.add(10, DAY, thread=none, sent=True)
    index.add(11, 2 * DAY, thread=none)
    index.add(12, 2 * DAY, thread=9)
    assert built(index, 11)["thread"] == built(index, 12)["thread"]


def test_an_answer_to_an_answer_does_not_leak_either(index: FakeIndex) -> None:
    index.add(11, 2 * DAY, thread=7)
    before = built(index, 11)
    index.add(12, 2 * DAY + 60, thread=7, sent=True, refs=(11,))
    index.add(13, 2 * DAY - 30, thread=7, refs=(12,))
    assert built(index, 11) == before


def test_all_reply_marks_go_and_an_empty_subject_is_said(index: FakeIndex) -> None:
    index.add(11, DAY, subject="Re: Fwd: Budget")
    index.add(12, DAY, subject="Budget")
    index.add(13, DAY, subject="Re: ?")
    assert built(index, 11)["subject"] == built(index, 12)["subject"]
    assert len(built(index, 13)["subject"]) == 1


def test_a_short_key_is_refused(index: FakeIndex) -> None:
    with pytest.raises(ValueError, match="key"):
        Builder([], b"")


def test_a_key_file_that_is_a_link_is_refused(tmp_path: Path) -> None:
    (tmp_path / "elsewhere").write_bytes(KEY)
    (tmp_path / "email").mkdir()
    (tmp_path / "email" / "key").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError, match="key"):
        load_key(tmp_path / "email")


def test_an_unfinished_key_is_never_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise OSError("stopped")

    with monkeypatch.context() as m:
        m.setattr("ypka.email.features.os.link", fail)
        with pytest.raises(OSError, match="stopped"):
            load_key(tmp_path)
    assert len(load_key(tmp_path)) == 32
