"""Which messages were on screen, and for about how long (the email DESIGN, section 5).

SeeSaw sees window titles, not messages, so a message is recognized by the subject in the title.
What comes out holds keys, times and counts, and has no place for a title or text (FR-021).
How each client writes its titles is an assumption until the session with test messages (E5).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal
from urllib.parse import urlsplit

from ypka.email.index import OWN
from ypka.email.index import Message as Stored

type Client = Literal["gmail web", "proton web", "proton app", "mail app"]

LONGEST_LOOK_S = 120.0
"""SeeSaw reports changes, so silence may be reading or an empty chair. Longer is not counted."""
LATE_S = 5.0
"""A sight of the message before, this soon after the next one was opened, is only late, if that
message had been seen in its own time."""
APART_S = 10.0
"""The least time between two openings of a session."""
KNOWN, FEWEST_RIGHT, MOST_WRONG = 20, 16, 1  # NFR-009

_HOSTS: dict[str, Client] = {"mail.google.com": "gmail web", "mail.proton.me": "proton web"}
_APPS: dict[str, Client] = {"Proton Mail": "proton app", "Mail": "mail app"}
_CHROME = " - Google Chrome"
_LIST = re.compile(
    r"(?:inbox|starred|snoozed|sent|sent mail|drafts|all mail|spam|trash|archive|search results)"
    r"(?: \([\d.,]+\))?"
)
_REPLY = re.compile(r"(?:(?:re|fwd?) ?: ?)+")


@dataclass(frozen=True, slots=True)
class Sighting:
    """One event SeeSaw reported, of any app."""

    id: str
    at: float
    """Cut to the whole second, as Schaumbett gives it."""
    app: str | None
    url: str | None = field(repr=False)
    title: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Message:
    key: str
    """Opaque (NFR-006), as is ``thread``."""
    thread: str
    addresses: frozenset[str] = field(repr=False)
    """Its account's: a client shows one of them in the title. None if not known."""
    subject: str = field(repr=False)
    arrived: float


@dataclass(frozen=True, slots=True)
class Match:
    message: str
    client: Client
    at: float


@dataclass(frozen=True, slots=True)
class Matches:
    matches: tuple[Match, ...]
    ambiguous: int
    """Titles that fit messages of more than one thread: counted, never guessed."""
    other_account: int
    """Titles that name an address no message has: its account is not read, or not recognized."""
    unmatched: int
    """Titles that name a message, but none that is known."""
    unread: int
    """Titles of a mail client that are not written as expected."""


@dataclass(frozen=True, slots=True)
class Exposure:
    """A message without one was not necessarily unseen: it is not known (FR-022)."""

    message: str
    client: Client
    first_seen: float
    last_seen: float
    sightings: int
    estimated_s: float | None
    """From each sighting to the next event of any app; 0 is less than a second. None if nothing
    came later."""


@dataclass(frozen=True, slots=True)
class Opening:
    """A test message opened in the session, and when."""

    message: str
    at: float


@dataclass(frozen=True, slots=True)
class Score:
    opened: int
    right: int
    """Openings matched to their own message and to no other."""
    wrong: int
    """Matches to another message, each message once per opening."""
    missed: int
    """Openings matched to nothing."""

    @property
    def passes(self) -> bool:
        return self.opened == KNOWN and self.right >= FEWEST_RIGHT and self.wrong <= MOST_WRONG


def match(sightings: Iterable[Sighting], messages: Iterable[Message]) -> Matches:
    index = _index(messages)
    found: list[Match] = []
    tally: Counter[str] = Counter()
    for seen in sightings:
        got = _find(seen, index)
        if isinstance(got, Match):
            found.append(got)
        elif got:
            tally[got] += 1
    return Matches(
        tuple(found),
        tally["ambiguous"],
        tally["other account"],
        tally["unmatched"],
        tally["unread"],
    )


def received(mail: Iterable[Stored]) -> list[Message]:
    """What the owner received, from Mail.app's index."""
    mail = list(mail)
    own = _own_addresses(mail)
    return [
        Message(
            str(m.message_id),
            f"thread {m.thread}" if m.thread > 0 else f"message {m.message_id}",  # in none
            own.get(m.account, frozenset()),
            m.subject,
            m.at,
        )
        for m in mail
        if not m.sent
    ]


def _own_addresses(mail: Iterable[Stored]) -> dict[str, frozenset[str]]:
    """By account, the addresses it sends from, since the index names an account by an id only.
    Gmail's title has the login's address, which need not be the one most mail is sent from. A rare
    one is left out: it may be a stray copy. One that two accounts have belongs to the one that
    sends most of its mail from it, or else to neither: then messages are missed, which shows as
    ``other_account``, and none is taken for another."""
    senders: dict[str, Counter[str]] = defaultdict(Counter)
    for m in mail:
        if m.sent and m.sender:
            senders[m.account][even(m.sender)] += 1
    has = {
        account: {a for a, n in tally.items() if n >= OWN * tally.total()}
        for account, tally in senders.items()
    }
    most = {
        account: {a for a, n in tally.items() if n * 2 > tally.total()}
        for account, tally in senders.items()
    }
    claims = Counter(a for addresses in has.values() for a in addresses)
    firm = Counter(a for addresses in most.values() for a in addresses)
    return {
        account: frozenset(
            a for a in has[account] if claims[a] == 1 or (a in most[account] and firm[a] == 1)
        )
        for account in senders
    }


@dataclass(frozen=True, slots=True)
class _Index:
    by_subject: Mapping[str, Sequence[Message]] = field(repr=False)
    addresses: frozenset[str] = field(repr=False)


def _index(messages: Iterable[Message]) -> _Index:
    by_subject: dict[str, list[Message]] = defaultdict(list)
    addresses: set[str] = set()
    for message in messages:
        by_subject[plain(message.subject)].append(message)
        addresses.update(map(even, message.addresses))
    return _Index(by_subject, frozenset(addresses))


def _find(
    seen: Sighting, index: _Index
) -> Match | Literal["ambiguous", "other account", "unmatched", "unread"] | None:
    """The message a sighting shows, or why there is none; None if it shows no message at all."""
    client = client_of(seen)
    if client is None:
        return None
    named = _named(seen.title or "", client)
    if named is None:
        return "unread"
    shown, account = named
    subject = plain(shown)
    if not subject or _LIST.fullmatch(even(shown)):
        return None
    address = even(account) if account is not None else None
    if address is not None and address not in index.addresses:
        return "other account"
    fits = [
        m
        for m in index.by_subject.get(subject, ())
        if m.arrived < math.floor(seen.at) + 1
        and (address is None or address in map(even, m.addresses))
    ]
    if not fits:
        return "unmatched"
    if len({m.thread for m in fits}) > 1:
        return "ambiguous"
    return Match(max(fits, key=lambda m: m.arrived).key, client, seen.at)


def exposures(sightings: Iterable[Sighting], messages: Iterable[Message]) -> list[Exposure]:
    """One row per message and client. Give every app's events, since they end a look, and those
    of one second in the order they happened."""
    ordered = sorted(sightings, key=lambda s: s.at)
    index = _index(messages)
    rows: dict[tuple[str, Client], list[tuple[float, float | None]]] = defaultdict(list)
    for n, seen in enumerate(ordered):
        later = ordered[n + 1].at if n + 1 < len(ordered) else None
        look = min(later - seen.at, LONGEST_LOOK_S) if later is not None else None
        got = _find(seen, index)
        if isinstance(got, Match):
            rows[got.message, got.client].append((seen.at, look))
    out = []
    for (message, client), looks in rows.items():
        times = [at for at, _ in looks]
        timed = [look for _, look in looks if look is not None]
        total = sum(timed) if timed else None
        out.append(Exposure(message, client, min(times), max(times), len(looks), total))
    return out


def score(found: Iterable[Match], openings: Sequence[Opening], client: Client, end: float) -> Score:
    """How well a session's openings were recognized. Each lasts until the next, the last until
    ``end``. Raises ``ValueError`` for a session that cannot be judged."""
    ordered = sorted(openings, key=lambda o: o.at)
    if any(a.message == b.message for a, b in pairwise(ordered)):
        raise ValueError("a session does not open one message twice in a row")
    starts = [o.at for o in ordered] + [end]
    if any(b - a < APART_S for a, b in pairwise(starts)):
        raise ValueError(f"a session leaves {APART_S:.0f} s after each opening")
    mine = [m for m in found if m.client == client]
    right = wrong = missed = 0
    before: str | None = None  # the opening before, if it was recognized
    for opening, (a, b) in zip(ordered, pairwise(map(math.floor, starts)), strict=True):
        named = {
            m.message
            for m in mine
            if a <= m.at < b and not (m.message == before and m.at < a + LATE_S)
        }
        others = named - {opening.message}
        wrong += len(others)
        right += named == {opening.message}
        missed += not named
        before = opening.message if opening.message in named else None
    return Score(len(ordered), right, wrong, missed)


def client_of(seen: Sighting) -> Client | None:
    if seen.url:
        try:
            return _HOSTS.get(urlsplit(seen.url).hostname or "")
        except ValueError:
            return None
    return _APPS.get(seen.app or "")


def _named(title: str, client: Client) -> tuple[str, str | None] | None:
    """The subject and account in a title such as "<subject> - <account> - Gmail". None if it is
    not written so: SeeSaw cuts long titles, and what is left must not pass for a short one."""
    if client == "mail app":  # its windows are titled with the subject alone
        return title, None
    if client != "proton app" and _CHROME in title:  # a profile's name may follow
        title = title[: title.rindex(_CHROME)]
    bar = " - " if client == "gmail web" else " | "
    parts = title.rsplit(bar, 2)
    if len(parts) != 3 or "@" not in parts[1]:
        return None
    subject, account, brand = parts
    if client == "gmail web":  # an organization's is "<its name> Mail"
        written = brand == "Gmail" or brand.endswith(" Mail")
    else:
        written = brand == "Proton Mail"
    return (subject, account) if written else None


def even(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def plain(subject: str) -> str:
    text = even(subject)
    marks = _REPLY.match(text)
    return text[marks.end() :] if marks else text
