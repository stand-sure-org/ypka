"""Which messages were on screen, and for about how long (the email DESIGN, section 5).

SeeSaw sees window titles, not messages, so a message is recognized by the subject in the title.
What comes out holds keys, times and counts, and has no place for a title or text (FR-021).
How each client writes its titles is an assumption until the session with test messages (E5).
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal
from urllib.parse import urlsplit

type Client = Literal["gmail web", "proton web", "proton app", "mail app"]

LONGEST_LOOK_S = 120.0
"""SeeSaw reports changes, so silence may be reading or an empty chair. Longer is not counted."""
LATE_S = 5.0
"""A sight of the message before, this soon after the next one was opened, is only late."""
KNOWN, FEWEST_RIGHT, MOST_WRONG = 20, 16, 1  # NFR-009

_HOSTS: dict[str, Client] = {"mail.google.com": "gmail web", "mail.proton.me": "proton web"}
_APPS: dict[str, Client] = {"Proton Mail": "proton app", "Mail": "mail app"}
# "<subject> - <account> - Gmail", or with bars. Greedy: a subject may hold the separator too.
_TITLE = re.compile(r"(?P<subject>.*)(?: - | \| )[^\s@|]+@[^\s@|]+(?: - | \| ).+", re.DOTALL)
_LIST = re.compile(
    r"(?:inbox|starred|snoozed|sent|sent mail|drafts|all mail|spam|trash|archive|search results)"
    r"(?: \([\d.,]+\))?"
)
_REPLY = re.compile(r"(?:(?:re|fwd?|aw|wg|sv) ?: ?)+")


@dataclass(frozen=True, slots=True)
class Sighting:
    """One event SeeSaw reported, of any app."""

    id: str
    at: float
    app: str | None
    url: str | None = field(repr=False)
    title: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Message:
    key: str
    """Opaque (NFR-006), as is ``thread``."""
    thread: str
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
    unmatched: int
    """Titles of a mail client that fit no message."""


@dataclass(frozen=True, slots=True)
class Exposure:
    """A message without one was not necessarily unseen: it is not known (FR-022)."""

    message: str
    client: Client
    first_seen: float
    last_seen: float
    sightings: int
    estimated_s: float | None
    """From each sighting to the next event of any app. None if nothing came later."""


@dataclass(frozen=True, slots=True)
class Opening:
    """A test message opened in the session, and when."""

    message: str
    at: float


@dataclass(frozen=True, slots=True)
class Score:
    opened: int
    right: int
    wrong: int

    @property
    def missed(self) -> int:
        return self.opened - self.right - self.wrong

    @property
    def passes(self) -> bool:
        return self.opened == KNOWN and self.right >= FEWEST_RIGHT and self.wrong <= MOST_WRONG


def match(sightings: Iterable[Sighting], messages: Iterable[Message]) -> Matches:
    by_subject: dict[str, list[Message]] = defaultdict(list)
    for message in messages:
        by_subject[_plain(message.subject)].append(message)
    found: list[Match] = []
    ambiguous = unmatched = 0
    for seen in sightings:
        client = _client(seen)
        subject = _subject(seen, client) if client else ""
        if client is None or not subject:
            continue
        fits = [m for m in by_subject.get(subject, ()) if m.arrived <= seen.at]
        if not fits:
            unmatched += 1
        elif len({m.thread for m in fits}) > 1:
            ambiguous += 1
        else:
            found.append(Match(max(fits, key=lambda m: m.arrived).key, client, seen.at))
    return Matches(tuple(found), ambiguous, unmatched)


def exposures(sightings: Iterable[Sighting], messages: Iterable[Message]) -> list[Exposure]:
    """One row per message and client. Give every app's events: they end a look."""
    ordered = sorted(sightings, key=lambda s: s.at)
    times = sorted({s.at for s in ordered})
    looks = {a: min(b - a, LONGEST_LOOK_S) for a, b in pairwise(times)}
    rows: dict[tuple[str, Client], set[float]] = defaultdict(set)
    counts: dict[tuple[str, Client], int] = defaultdict(int)
    for m in match(ordered, messages).matches:
        rows[m.message, m.client].add(m.at)
        counts[m.message, m.client] += 1
    out = []
    for (message, client), at in rows.items():
        known = [looks[t] for t in at if t in looks]
        total = sum(known) if known else None
        n = counts[message, client]
        out.append(Exposure(message, client, min(at), max(at), n, total))
    return out


def score(found: Iterable[Match], openings: Sequence[Opening], client: Client) -> Score:
    """Each opening is right, wrong or missed; one matched both ways is wrong. It lasts until the
    next opening."""
    ordered = sorted(openings, key=lambda o: o.at)
    mine = [m for m in found if m.client == client]
    right = wrong = 0
    for n, opening in enumerate(ordered):
        end = ordered[n + 1].at if n + 1 < len(ordered) else float("inf")
        before = ordered[n - 1].message if n else None
        named = {
            m.message
            for m in mine
            if opening.at <= m.at < end and not (m.message == before and m.at < opening.at + LATE_S)
        }
        if named - {opening.message}:
            wrong += 1
        elif named:
            right += 1
    return Score(len(ordered), right, wrong)


def _client(seen: Sighting) -> Client | None:
    if seen.url:
        try:
            return _HOSTS.get(urlsplit(seen.url).hostname or "")
        except ValueError:
            return None
    return _APPS.get(seen.app or "")


def _subject(seen: Sighting, client: Client) -> str:
    """The subject the title names, made plain; empty for a list of messages."""
    title = seen.title or ""
    if client != "mail app":  # its windows are titled with the subject alone
        named = _TITLE.fullmatch(title)
        title = named["subject"] if named else ""
    subject = _plain(title)
    return "" if _LIST.fullmatch(subject) else subject


def _plain(subject: str) -> str:
    text = " ".join(unicodedata.normalize("NFKC", subject).casefold().split())
    marks = _REPLY.match(text)
    return text[marks.end() :] if marks else text
