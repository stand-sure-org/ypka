"""What was known when a message arrived, as keyed hashes (FR-010, FR-011, NFR-006).

Attachments are left out: in the index they are far more common on mail that was opened, and it is
not known whether opening is what records them.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path

from ypka.digest.store import private_dir
from ypka.email.index import Message

WORD = re.compile(r"[^\W_]{2,}")
REPLY = re.compile(r"^\s*(re|fwd?|aw|wg)\s*:", re.IGNORECASE)
KEY_BYTES = 32

Groups = Mapping[str, tuple[str, ...]]


def load_key(directory: Path) -> bytes:
    """This Mac's secret for the hashes. Without one, a hash of an address could be guessed."""
    private_dir(directory)
    path = directory / "key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as file:
            file.write(os.urandom(KEY_BYTES))
    key = path.read_bytes()
    if len(key) != KEY_BYTES:
        raise ValueError(f"the key in {directory} is damaged; what was learned with it is lost")
    return key


class Builder:
    def __init__(self, mail: Iterable[Message], key: bytes) -> None:
        self._key = key
        self._threads: dict[int, list[Message]] = defaultdict(list)
        for m in mail:
            self._threads[m.thread].append(m)

    def groups(self, message: Message) -> Groups:
        address = message.sender.strip().casefold()
        subject = REPLY.sub("", message.subject.casefold())
        when = datetime.fromtimestamp(message.at)
        # A message that refers to this one came later, whatever its clock says.
        before = [
            m
            for m in self._threads[message.thread]
            if m.at < message.at and message.message_id not in m.refs
        ]
        return {
            "sender": (self._hash("address", address),),
            "domain": (self._hash("domain", address.rpartition("@")[2]),),
            "subject": tuple(self._hash("word", w) for w in sorted(set(WORD.findall(subject)))),
            "bulk": (f"list={message.in_list:d}", f"unsubscribe={message.unsubscribe:d}"),
            "thread": (
                f"earlier={min(sum(not m.sent for m in before), 3)}",
                f"owner_wrote={any(m.sent for m in before):d}",
                f"re={REPLY.match(message.subject) is not None:d}",
            ),
            "time": (f"hour={when.hour // 4}", f"weekend={when.weekday() >= 5:d}"),
        }

    def _hash(self, kind: str, value: str) -> str:
        return hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:16]
