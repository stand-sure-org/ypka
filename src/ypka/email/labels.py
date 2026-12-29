"""Did the owner reply in time? The one label history can give (FR-006, FR-017, FR-019)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ypka.email.index import Message

DAY = 86_400
HORIZON = 7 * DAY
SETTLED = 30 * DAY
"""Younger mail is left out: Mail.app may not have fetched a reply sent elsewhere yet."""

REPLIED = "replied"
UNANSWERED = "unanswered"


@dataclass(frozen=True, slots=True)
class Example:
    message: Message
    outcome: str
    known_at: int
    """When the outcome could first be known. Learning from it earlier would use the future."""


def replies(mail: Iterable[Message], *, now: int) -> Iterator[Example]:
    mail = list(mail)
    answered_at = _reply_times(mail)
    for message in mail:
        if message.sent or now - message.at < SETTLED:
            continue
        replied = answered_at.get(message.message_id)
        if replied is not None and replied - message.at <= HORIZON:
            yield Example(message, REPLIED, replied)
        elif replied is None and message.answered:
            continue  # answered, but nobody knows when
        else:
            yield Example(message, UNANSWERED, message.at + HORIZON)


def _reply_times(mail: list[Message]) -> dict[int, int]:
    """The first reply to each message. A reply refers to the whole thread before it, so only the
    latest message it refers to is the one answered."""
    received = {m.message_id: m for m in mail if not m.sent}
    times: dict[int, int] = {}
    for reply in mail:
        if not reply.sent:
            continue
        before = [m for ref in reply.refs if (m := received.get(ref))]
        if before:
            # One that another refers to is the earlier of the two, whatever the clocks say.
            named = frozenset().union(*(m.refs for m in before))
            last = [m for m in before if m.message_id not in named] or before
            answered = max(last, key=lambda m: (m.at, m.message_id))
            at = max(reply.at, answered.at)  # clocks differ; a reply is never first
            times[answered.message_id] = min(at, times.get(answered.message_id, at))
    return times
