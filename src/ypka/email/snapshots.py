"""What becomes of each recent message, seen every few minutes (FR-005, FR-009, DESIGN 4).

Mail.app keeps today's state and not when it was reached, so each look is compared with the last and
every change is saved with the time it was first seen. Stored are keyed ids, keyed features, times
and yes or no: no sender, subject, address or account (NFR-006). Mail is only read (FR-001).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from ypka.digest.store import default_dir, private_db
from ypka.email import index, labels
from ypka.email.features import Builder, load_key
from ypka.email.index import Message

WATCHED = 60 * labels.DAY
FACTS = ("there", "inbox", "read", "flagged", "answered", "replied", "trash", "spam")

SCHEMA = """
CREATE TABLE IF NOT EXISTS look (at INTEGER PRIMARY KEY, messages INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS message (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, arrived INTEGER NOT NULL,
  first_seen INTEGER NOT NULL, features TEXT NOT NULL, first_state TEXT NOT NULL,
  state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS change (
  id TEXT NOT NULL, fact TEXT NOT NULL, value INTEGER NOT NULL, after INTEGER NOT NULL,
  seen INTEGER NOT NULL, together INTEGER NOT NULL, PRIMARY KEY (id, fact, seen));
"""
"""``change``: it happened after the look at ``after`` and by the one at ``seen``. ``together`` is
how many messages changed in the same way in that look, so that bulk changes can be told apart."""


class Refused(Exception):
    """No look was saved. The message never holds anything from the mail."""


def take(directory: Path, mail_index: Path, accounts: Sequence[str], *, now: int) -> Counter[str]:
    """One look. Returns counts only."""
    if not accounts:
        raise Refused("no accounts are listed, so nothing is read")
    accounts = sorted(set(accounts))
    mail, aside = index.read_with_aside(mail_index, accounts)
    if not mail:
        raise Refused("the index holds no mail; Mail.app may be rebuilding it")
    key = load_key(directory)
    replied = labels.reply_times(mail)
    current = {_id(key, m.message_id): m for m in mail if not m.sent and now - m.at < WATCHED}
    gone_to = {_id(key, number): place for number, place in aside.items()}

    db = private_db(directory, "snapshots.db")
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT max(at) FROM look").fetchone()[0]
            if last is not None and now <= last:
                raise Refused("the clock is behind the last look")
            known = dict(
                db.execute("SELECT id, state FROM message WHERE arrived > ?", (now - WATCHED,))
            )
            changes = []
            for name, before in known.items():
                m = current.get(name)
                state = _state(m, replied) if m else _gone(before, gone_to.get(name))
                changes += [
                    (name, fact, new)
                    for fact, old, new in zip(FACTS, before, state, strict=True)
                    if old != new
                ]
                if state != before:
                    db.execute("UPDATE message SET state = ? WHERE id = ?", (state, name))
            together = Counter((fact, value) for _, fact, value in changes)
            db.executemany(
                "INSERT INTO change VALUES (?, ?, ?, ?, ?, ?)",
                [(i, fact, int(v), last, now, together[fact, v]) for i, fact, v in changes],
            )
            builder = Builder(mail, key)
            new = [(name, m) for name, m in current.items() if name not in known]
            for name, m in new:
                state = _state(m, replied)
                features = json.dumps(builder.groups(m), sort_keys=True)
                account = chr(ord("A") + accounts.index(m.account))
                db.execute(
                    "INSERT INTO message VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, account, m.at, now, features, state, state),
                )
            db.execute("INSERT INTO look VALUES (?, ?)", (now, len(current)))
    finally:
        db.close()
    return Counter(watched=len(current), new=len(new), changes=len(changes))


def status(directory: Path) -> dict[str, object]:
    """Counts and times, for this Mac only (NFR-010)."""
    if not (directory / "snapshots.db").exists():
        return {"looks": 0}
    db = private_db(directory, "snapshots.db")
    try:
        db.executescript(SCHEMA)
        looks, first, last = db.execute("SELECT count(*), min(at), max(at) FROM look").fetchone()
        messages = db.execute("SELECT count(*) FROM message").fetchone()[0]
        rows = db.execute("SELECT fact, value, count(*) FROM change GROUP BY fact, value")
        changes = {f"{fact}={value}": count for fact, value, count in rows}
    finally:
        db.close()
    return {
        "looks": looks,
        "first": first,
        "last": last,
        "messages": messages,
        "changes": changes,
    }


def _state(m: Message, replied: dict[int, int]) -> str:
    """One character per fact, in the order of FACTS."""
    facts = (True, m.inbox, m.read, m.flagged, m.answered, m.message_id in replied, False, False)
    return "".join(str(int(fact)) for fact in facts)


def _gone(before: str, place: str | None) -> str:
    """It left all mail. Nobody unread or unflagged it, so those stay as they were last seen,
    and so does "trash" when the index forgets the message altogether."""
    was = dict(zip(FACTS, before, strict=True))
    was |= {"there": "0", "inbox": "0"}
    if place is not None:
        was |= {kind: str(int(place == kind)) for kind in ("trash", "spam")}
    return "".join(was[fact] for fact in FACTS)


def _id(key: bytes, number: int) -> str:
    return hmac.new(key, f"message\0{number}".encode(), hashlib.sha256).hexdigest()[:32]


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["take"], ["status"]):
        print("usage: python -m ypka.email.snapshots take|status", file=sys.stderr)
        return 2
    directory = default_dir().parent / "email"
    try:
        if args == ["status"]:
            found: object = status(directory)
        else:
            listed = directory / "accounts"
            accounts = listed.read_text().split() if listed.exists() else []
            found = dict(take(directory, index.default_path(), accounts, now=int(time.time())))
    except Refused as exc:
        print(f"ypka: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # the type only: a message can quote the mail
        print(f"ypka: no look was saved ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(found, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
