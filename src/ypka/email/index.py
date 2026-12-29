"""Mail.app's own index of messages, opened read-only (FR-001 to FR-004, DESIGN 3).

Apple does not document it, so its shape is checked first and anything unexpected stops the reader.
Errors name a table, never a value.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ANSWERED = 1 << 2
"""In ``messages.flags``. The only bit read from it: most of the others change after arrival."""

NEEDED = {
    "mailboxes": {"ROWID", "url"},
    "addresses": {"ROWID", "address"},
    "subjects": {"ROWID", "subject"},
    "labels": {"message_id", "mailbox_id"},
    "message_references": {"message", "reference"},
    "messages": {
        "ROWID", "message_id", "mailbox", "sender", "subject", "date_received", "flags",
        "read", "flagged", "deleted", "conversation_id", "list_id_hash", "unsubscribe_type",
    },
}  # fmt: skip


ASIDE = {"[gmail]/trash": "trash", "[gmail]/bin": "trash", "[gmail]/spam": "spam"}

OWN = 0.01
"""The share of the sent mail an address needs to count as the owner's."""


class IndexChanged(Exception):
    """The index is not there, or not as this reader knows it."""


@dataclass(frozen=True, slots=True)
class Message:
    message_id: int
    """Mail.app's number for the message's own id: the same in every account and mailbox."""
    account: str = field(repr=False)
    at: int
    """When it was received (Unix seconds)."""
    sender: str = field(repr=False)
    subject: str = field(repr=False)
    thread: int
    in_list: bool
    unsubscribe: bool
    sent: bool
    """Written by the owner."""
    refs: frozenset[int] = field(repr=False)
    """The messages it refers to: the one it answers and that one's ancestors."""
    inbox: bool
    """Later fact: it is in the inbox now. Never a feature (FR-011)."""
    answered: bool
    """Later fact, as above."""
    read: bool = False
    """Later fact, as above."""
    flagged: bool = False
    """Later fact, as above."""


def default_path() -> Path:
    """The newest version's index. Mail.app keeps one directory per version, as ``V10``."""
    found = (Path.home() / "Library" / "Mail").glob("V*/MailData/Envelope Index")
    versions = [(int(p.parts[-3][1:]), p) for p in found if p.parts[-3][1:].isdigit()]
    if not versions:
        raise IndexChanged("Mail.app's index was not found")
    return max(versions)[1]


def read(path: Path, accounts: Sequence[str]) -> list[Message]:
    """The mail of the listed accounts, oldest first, each message once."""
    if not accounts:
        return []
    with _opened(path) as db:
        return _read(db, accounts)


def read_with_aside(path: Path, accounts: Sequence[str]) -> tuple[list[Message], dict[int, str]]:
    """The mail as ``read`` gives it, and what is in the trash or in spam: id to ``trash`` or
    ``spam``. Both come from one view, so a message on its way is in one of them. Mail.app does not
    keep every trashed message, so a message may still be in neither."""
    if not accounts:
        return [], {}
    with _opened(path) as db:
        return _read(db, accounts), _aside(db, accounts)


@contextmanager
def _opened(path: Path) -> Iterator[sqlite3.Connection]:
    db = None
    try:
        db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
        db.execute("BEGIN")  # one view of the file while Mail.app writes to it
        _check(db)
        yield db
    except sqlite3.Error as exc:  # the type only: a message can quote a value
        raise IndexChanged(f"Mail.app's index cannot be read ({type(exc).__name__})") from None
    finally:
        if db is not None:
            db.close()


def _aside(db: sqlite3.Connection, accounts: Sequence[str]) -> dict[int, str]:
    kinds = {
        row: kind
        for row, url in db.execute("SELECT ROWID, url FROM mailboxes")
        if (kind := ASIDE.get(_place(url, accounts) or ""))
    }
    labelled = {
        message: kinds[mailbox]
        for message, mailbox in db.execute("SELECT message_id, mailbox_id FROM labels")
        if mailbox in kinds
    }
    rows = db.execute(
        "SELECT ROWID, message_id, mailbox FROM messages WHERE deleted = 0 AND message_id != 0"
    )
    return {
        mid: kind for row, mid, mailbox in rows if (kind := kinds.get(mailbox) or labelled.get(row))
    }


def _place(url: str, accounts: Sequence[str]) -> str | None:
    """A mailbox's whole path, for a listed account: a folder of the owner's may be "Old/Inbox"."""
    parts = urlsplit(url)
    if parts.scheme != "imap" or parts.netloc not in accounts:
        return None
    return unquote(parts.path).strip("/").casefold().replace("[google mail]", "[gmail]")


def _check(db: sqlite3.Connection) -> None:
    for table, columns in NEEDED.items():
        found = {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
        if not columns <= found:
            raise IndexChanged(f"Mail.app's index has changed: table {table}")


def _read(db: sqlite3.Connection, accounts: Sequence[str]) -> list[Message]:
    all_mail: dict[int, str] = {}
    inbox: dict[int, str] = {}
    sent: dict[int, str] = {}
    left_out: set[int] = set()
    for row, url in db.execute("SELECT ROWID, url FROM mailboxes"):
        place = _place(url, accounts)
        if place is None:
            continue
        account = urlsplit(url).netloc
        match place:
            case "[gmail]/all mail":
                all_mail[row] = account
            case "inbox":
                inbox[row] = account
            case "[gmail]/sent mail":
                sent[row] = account
            case "[gmail]/drafts" | "[gmail]/spam" | "[gmail]/trash" | "[gmail]/bin":
                left_out.add(row)
    # Only Gmail's layout is known: all mail in one mailbox, and labels for the rest.
    if any(set(kind.values()) != set(accounts) for kind in (all_mail, inbox, sent)):
        raise IndexChanged("a listed account has no mailboxes of the kind this reader knows")

    in_inbox = _labelled(db, inbox)
    by_owner = _labelled(db, sent)
    skip = _labelled(db, left_out)
    refs: dict[int, set[int]] = defaultdict(set)
    for message, reference in db.execute("SELECT message, reference FROM message_references"):
        refs[message].add(reference)

    marks = ", ".join("?" * len(all_mail))
    rows = db.execute(  # only the number of marks varies
        "SELECT m.ROWID, m.message_id, m.mailbox, m.date_received, a.address, s.subject,"  # noqa: S608
        " m.conversation_id, m.list_id_hash, m.unsubscribe_type, m.flags, m.read, m.flagged"
        " FROM messages m LEFT JOIN addresses a ON a.ROWID = m.sender"
        " LEFT JOIN subjects s ON s.ROWID = m.subject"
        " WHERE m.deleted = 0 AND m.date_received > 0 AND m.message_id != 0"
        f" AND m.mailbox IN ({marks})"
        " ORDER BY m.date_received, m.ROWID",
        tuple(all_mail),
    )
    found: dict[int, Message] = {}
    for row, mid, box, at, sender, subject, thread, in_list, unsubscribe, flags, *seen in rows:
        if row in skip:
            continue
        copy = Message(
            message_id=mid,
            account=all_mail[box],
            at=at,
            sender=sender or "",
            subject=subject or "",
            thread=thread,
            in_list=bool(in_list),
            unsubscribe=bool(unsubscribe),
            sent=row in by_owner,
            refs=frozenset(refs.get(row, ())),
            inbox=row in in_inbox,
            answered=bool(flags & ANSWERED),
            read=bool(seen[0]),
            flagged=bool(seen[1]),
        )
        first = found.get(mid)
        found[mid] = copy if first is None else _merged(first, copy)
    own = _own(found.values())
    return [m for m in found.values() if m.sent or m.sender.casefold() not in own]


def _own(mail: Iterable[Message]) -> set[str]:
    """The addresses the owner sends from. Mail.app can keep a copy of the owner's mail that is not
    marked as sent, under another id, and mail between two accounts may arrive before its sent copy
    is there. Neither is received mail. A rare address may be someone else's mail, filed as sent."""
    senders = Counter(m.sender.casefold() for m in mail if m.sent and m.sender)
    return {address for address, n in senders.items() if n >= OWN * senders.total()}


def _merged(first: Message, copy: Message) -> Message:
    """One message in two accounts: as it first arrived, with what either copy says of it."""
    return replace(
        first,
        in_list=first.in_list or copy.in_list,
        unsubscribe=first.unsubscribe or copy.unsubscribe,
        sent=first.sent or copy.sent,
        refs=first.refs | copy.refs,
        inbox=first.inbox or copy.inbox,
        answered=first.answered or copy.answered,
        read=first.read or copy.read,
        flagged=first.flagged or copy.flagged,
    )


def _labelled(db: sqlite3.Connection, mailboxes: Iterable[int]) -> set[int]:
    rows = db.execute("SELECT message_id, mailbox_id FROM labels")
    wanted = set(mailboxes)
    return {message for message, mailbox in rows if mailbox in wanted}
