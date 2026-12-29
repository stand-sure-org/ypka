"""What was known when a message arrived, as keyed hashes (FR-010, FR-011, NFR-006).

Attachments are left out: in the index they are far more common on mail that was opened, and it is
not known whether opening is what records them.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path

from ypka.digest.store import private_dir
from ypka.email.index import Message

WORD = re.compile(r"[^\W_]{2,}")
REPLY = re.compile(r"^(\s*(re|fwd?|aw|wg)\s*:)+", re.IGNORECASE)
KEY_BYTES = 32

Groups = Mapping[str, tuple[str, ...]]


def load_key(directory: Path) -> bytes:
    """This Mac's secret for the hashes. Without one, a hash of an address could be guessed."""
    private_dir(directory)
    path = directory / "key"
    if not path.is_symlink() and not path.exists():
        # Written in full, then given its name: nobody ever sees half a key.
        fd, unnamed = tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(os.urandom(KEY_BYTES))
            with contextlib.suppress(FileExistsError):  # another run was first: use its key
                os.link(unnamed, path)
        finally:
            os.unlink(unnamed)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        os.fchmod(file.fileno(), 0o600)
        key = file.read()
    if len(key) != KEY_BYTES:
        raise ValueError(f"the key in {directory} is damaged; what was learned with it is lost")
    return key


class Builder:
    def __init__(self, mail: Iterable[Message], key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError("the key has the wrong length")
        self._key = key
        self._threads: dict[int, list[Message]] = defaultdict(list)
        for m in mail:
            if m.thread > 0:  # otherwise it belongs to no thread
                self._threads[m.thread].append(m)

    def groups(self, message: Message) -> Groups:
        address = message.sender.strip().casefold()
        subject = REPLY.sub("", message.subject.casefold())
        when = datetime.fromtimestamp(message.at)  # this Mac's time: the owner's day
        before = self._before(message)
        return {
            "sender": (self._hash("address", address),),
            "domain": (self._hash("domain", address.partition("@")[2]),),
            "subject": tuple(
                self._hash("word", w) for w in sorted(set(WORD.findall(subject))) or [""]
            ),
            "bulk": (f"list={message.in_list:d}", f"unsubscribe={message.unsubscribe:d}"),
            "thread": (
                f"earlier={min(sum(not m.sent for m in before), 3)}",
                f"owner_wrote={any(m.sent for m in before):d}",
                f"re={REPLY.match(message.subject) is not None:d}",
            ),
            "time": (f"hour={when.hour // 4}", f"weekend={when.weekday() >= 5:d}"),
        }

    def _before(self, message: Message) -> list[Message]:
        """Earlier mail of the thread. What refers to this message, or to something that does,
        came later, whatever its clock says."""
        thread = self._threads.get(message.thread, [])
        later = {message.message_id}
        size = 0
        while size != len(later):
            size = len(later)
            later.update(m.message_id for m in thread if not later.isdisjoint(m.refs))
        return [m for m in thread if m.at < message.at and m.message_id not in later]

    def _hash(self, kind: str, value: str) -> str:
        return hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:16]
