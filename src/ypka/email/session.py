"""The session with test messages: what each client's actions look like, in SeeSaw and in Mail.app's
index (PLAN, E5 and E6; NFR-009).

A voice paces the owner, since a prompt in a terminal would put the message before on screen again.
``openings`` answers NFR-009; ``actions`` finds how late the index shows an action, and which facts
change. Only counts, seconds and the shapes of titles are printed (NFR-005). Mail is only read
(FR-001): the owner sends the test messages and does everything that is done to them.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from statistics import median
from typing import Any, cast, get_args

from ypka.digest.store import default_dir, private_dir
from ypka.email import index, labels
from ypka.email.exposure import (
    Client,
    Message,
    Opening,
    Sighting,
    client_of,
    even,
    match,
    plain,
    received,
    score,
)
from ypka.email.index import IndexChanged
from ypka.email.sightings import PASSWORD_ENV, Incomplete, read, schaumbett

READY_S, OPEN_S, BACK_S, ACT_S = 10.0, 12.0, 5.0, 20.0
LOOK_S = 3.0
FIRST_TRIES = 5
WATCH_S = 900.0
"""How long the index is watched once the owner is done: a change made elsewhere reaches Mail.app
later."""
LAG_S = 120.0
"""How long after a session its last events may still be on their way to Schaumbett."""
BACK = "back to the list"
DONE = "That was all. Thank you."

_NUMBERS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
]
_HARD = {
    "four": "ypka test four - second part - notes",
    "eight": "ypka test eight | a bar in the middle",
    "twelve": "ypka test twelve: caf\u00e9 na\u00efve r\u00e9sum\u00e9",
    "sixteen": "ypka test sixteen, whose subject goes on for longer than most subjects do so that "
    "a title bar may cut it before it ends",
}
OPENED = tuple(f"open {n}" for n in _NUMBERS)
AGAIN = tuple(OPENED[(7 * n + 11) % 20] for n in range(20))
"""The order of the repeat: each message once, none in its first place or next to its neighbour."""
ACTIONS: dict[str, tuple[str, ...]] = {
    "gmail web": ("open", "flag", "archive", "trash", "reply"),
    "mail app": ("open", "flag", "archive", "trash", "reply"),
    "phone": ("open", "flag", "archive", "trash", "reply"),
    "huginn": ("list", "read", "flag", "archive", "trash"),  # hermod only wraps it
}
"""For each client, one message per action."""

SHOWN = frozenset({"-", "|", "Gmail", "Google", "Chrome", "Proton", "Mail", "Inbox"})
"""The only words of a title that are printed."""
UNNAMED = "names no test message"
_ADDRESS = re.compile(r"\S+@\S+")

Facts = frozenset[str]
Look = Callable[[], Mapping[str, Facts]]
"""What is true of each message now, by key. One that is gone is not in it."""


class Refused(Exception):
    """The session cannot be held or judged. The message quotes nothing from the mail."""


def subjects() -> dict[str, str]:
    """Each test message's name and its subject."""
    named = {f"open {n}": _HARD.get(n, f"ypka test {n}") for n in _NUMBERS}
    acted = {f"{c} {a}": f"ypka try {c} {a}" for c, actions in ACTIONS.items() for a in actions}
    return named | acted


def needed(kind: str, client: str) -> list[str]:
    """The names of the test messages one session uses. An earlier one may have trashed its own."""
    return [f"{client} {a}" for a in ACTIONS[client]] if kind == "actions" else list(OPENED)


def check(mail: Iterable[index.Message], names: Iterable[str] | None = None) -> dict[str, str]:
    """The key of each test message, or of those named. Refuses mail that could not be judged
    later, so that the owner's time is not spent on it."""
    by_subject: dict[str, list[Message]] = {}
    for m in received(mail):
        by_subject.setdefault(plain(m.subject), []).append(m)
    known = subjects()
    found = {n: by_subject.get(plain(known[n]), []) for n in (known if names is None else names)}
    absent = sum(not got for got in found.values())
    if absent:
        raise Refused(
            f"{absent} of {len(found)} test messages are not there; one sent from the account it "
            "arrives in does not count"
        )
    if any(len(got) > 1 for got in found.values()):
        raise Refused("a test message is there more than once")
    messages = [got[0] for got in found.values()]
    if len({m.thread for m in messages}) < len(messages):
        raise Refused("some test messages are in one thread")
    if any(not m.addresses for m in messages):
        raise Refused("the address of the account they were sent to is not known")
    return {name: got[0].key for name, got in found.items()}


def receiving(
    mail_index: Path, accounts: Sequence[str], names: Iterable[str]
) -> tuple[str, dict[str, str]]:
    """The one account that has the test messages in its inbox, and their keys. Each is read alone:
    read together, mail from one listed account to another is the owner's own (FR-004). Where it was
    sent from, Mail.app can leave copies that do not say they were sent; they are in no inbox."""
    names = list(names)
    why = Refused("no accounts are listed, so nothing is read")
    for account in accounts:
        try:
            mail = [m for m in index.read(mail_index, [account]) if m.sent or m.inbox]
            return account, check(mail, names)
        except Refused as exc:
            why = exc
    raise why


def run(
    path: Path,
    client: str,
    kind: str,
    keys: Mapping[str, str],
    look: Look,
    *,
    account: str = "",
    say: Callable[[str], None],
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Hold one session and log it. A finished one is never replaced: doing it again until it
    passes would prove nothing."""
    if path.exists() and _held(_lines(path)):
        raise Refused("this session was held; doing it again is a decision to write down")
    path.unlink(missing_ok=True)
    failed = 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:

        def note(what: str, **more: Any) -> None:
            file.write(json.dumps({"what": what, "at": clock(), **more}) + "\n")
            file.flush()

        def looked() -> dict[str, Facts] | None:
            nonlocal failed
            try:
                now = look()
            except IndexChanged:  # Mail.app is writing; the next look will do
                failed += 1
                return None
            return {key: now.get(key, frozenset()) for key in keys.values()}

        def wait(seconds: float) -> None:
            nonlocal before
            until = clock() + seconds
            while (left := until - clock()) > 0:
                sleep(min(left, LOOK_S))
                now = looked()
                if now is None:
                    continue
                for key, facts in now.items():
                    for fact in sorted(facts ^ before.get(key, facts)):
                        note("change", message=key, fact=fact, on=fact in facts)
                before = now

        note("start", client=client, kind=kind, account=account)
        for _ in range(FIRST_TRIES):  # what was read before the session must be known
            first = looked()
            if first is not None:
                break
            sleep(LOOK_S)
        else:
            raise IndexChanged("Mail.app's index cannot be read now")
        before = first
        if kind == "repeat" and (n := sum("read" in facts for facts in before.values())):
            raise Refused(f"{n} of the test messages are read; mark them all unread first")
        for key, facts in before.items():
            if "read" in facts:
                note("read before", message=key)
        say(f"Ready with {client}. Show the list of test messages. Starting in ten seconds.")
        wait(READY_S)
        if kind != "actions":
            for name in AGAIN if kind == "repeat" else OPENED:
                note("did", message=keys[name], name=name)  # first: the owner may be quick
                say(name)
                wait(OPEN_S)
                say(BACK)
                wait(BACK_S)
        else:
            for action in ACTIONS[client]:
                note("did", message=keys[f"{client} {action}"], name=action)
                say(action)
                wait(ACT_S)
        note("done")
        say(DONE)
        wait(WATCH_S)
        note("end", failed_looks=failed)


def delays(path: Path) -> dict[str, dict[str, int]]:
    """For each action, the facts that changed and after how many seconds. It includes the owner's
    own second or two, and the time to the next look. No entry: not within the time watched."""
    lines = _finished(path)
    did = {x["message"]: x for x in lines if x["what"] == "did"}
    table: dict[str, dict[str, int]] = {x["name"]: {} for x in did.values()}
    for x in lines:
        act = did.get(x.get("message"))
        if x["what"] == "change" and act and x["at"] >= act["at"]:
            fact = f"{x['fact']} {'on' if x['on'] else 'off'}"
            table[act["name"]].setdefault(fact, round(x["at"] - act["at"]))
    return table


def span(path: Path) -> tuple[float, float]:
    """From the start until the owner was done; the watch after that is not part of it."""
    lines = _finished(path)
    return lines[0]["at"], next(x["at"] for x in lines if x["what"] == "done")


def corrected(path: Path) -> dict[str, str]:
    """The windows in which the owner opened another message than the one named, by the index alone:
    its name for each. A window changes only if its message was never read, and exactly one message
    was read before its own word while this was the latest such window. Else the key stays."""
    lines = _finished(path)
    did = [x for x in lines if x["what"] == "did"]
    read = {x["message"]: float("-inf") for x in lines if x["what"] == "read before"}
    for x in lines:
        if x["what"] == "change" and x["fact"] == "read" and x["on"]:
            read.setdefault(x["message"], x["at"])
    empty = [x for x in did if x["message"] not in read]
    early: dict[str, list[str]] = {}
    for x in did:
        at = read.get(x["message"], float("inf"))
        if at < x["at"] and (windows := [w for w in empty if w["at"] <= at]):
            early.setdefault(windows[-1]["name"], []).append(x["name"])
    return {window: names[0] for window, names in early.items() if len(names) == 1}


def result(
    path: Path, sightings: Sequence[Sighting], messages: Sequence[Message]
) -> dict[str, Any]:
    """NFR-009 for one client. ``messages`` is all received mail, so that a wrong match can show."""
    lines = _finished(path)
    client = cast(Client, lines[0]["client"])
    did = [x for x in lines if x["what"] == "did"]
    key = {x["name"]: x["message"] for x in did}
    other = corrected(path)
    named = [Opening(x["message"], x["at"]) for x in did]
    openings = [Opening(key[other.get(x["name"], x["name"])], x["at"]) for x in did]
    mine = [s for s in sightings if client_of(s) == client]
    found = match(mine, messages)
    judged = score(found.matches, openings, client, span(path)[1])
    return {
        "client": client,
        **asdict(judged),
        "passes": judged.passes,
        "corrected": other,
        "as_named": asdict(score(found.matches, named, client, span(path)[1])),
        "sightings": len(mine),
        "ambiguous": found.ambiguous,
        "other_account": found.other_account,
        "unmatched": found.unmatched,
        "unread": found.unread,
        "titles": dict(templates(mine, client)),
        "read": _read_marks(path),
    }


def _read_marks(path: Path) -> dict[str, int | None]:
    """How many of the opened messages the index then showed as read, and how late."""
    before = {x["message"] for x in _finished(path) if x["what"] == "read before"}
    opened = [x for x in _finished(path) if x["what"] == "did" and x["message"] not in before]
    table = delays(path)
    late = [table[x["name"]]["read on"] for x in opened if "read on" in table[x["name"]]]
    return {
        "unread_before": len(opened),
        "shown": len(late),
        "median_s": round(median(late)) if late else None,
        "longest_s": max(late, default=None),
    }


def templates(sightings: Iterable[Sighting], client: str) -> Counter[str]:
    """How the client writes its titles, with every word outside SHOWN hidden. A title that names no
    test message is counted and not shown at all."""
    return Counter(_shape(s.title or "") for s in sightings if client_of(s) == client)


def _shape(title: str) -> str:
    text = " ".join(unicodedata.normalize("NFKC", title).split())
    # The longest first: "ypka test six" also begins "ypka test sixteen".
    for subject in sorted(map(even, subjects().values()), key=len, reverse=True):
        cut = re.search(rf"(?<!\w){re.escape(subject)}(?!\w)", text, re.IGNORECASE)
        if cut:
            break
    else:
        return UNNAMED
    words = [*_masked(text[: cut.start()]), "<S>", *_masked(text[cut.end() :])]
    # A run of hidden words is one mark, so that their number does not show.
    return " ".join(w for n, w in enumerate(words) if w != "<?>" or words[n - 1 : n] != ["<?>"])


def _masked(text: str) -> list[str]:
    return [
        "<A>" if _ADDRESS.fullmatch(word) else word if word in SHOWN else "<?>"
        for word in text.split()
    ]


def _lines(path: Path) -> list[dict[str, Any]]:
    lines = []
    for line in path.read_text().splitlines():
        with suppress(ValueError):  # the last one may be cut off
            lines.append(json.loads(line))
    return lines


def _held(lines: Iterable[Mapping[str, Any]]) -> bool:
    """The owner did all of it, whether or not the watch after it came to its end."""
    return any(x["what"] == "done" for x in lines)


def _finished(path: Path) -> list[dict[str, Any]]:
    lines = _lines(path) if path.exists() else []
    if not _held(lines):
        raise Refused("this session was not held, or not to its end")
    return lines


def _look(mail_index: Path, accounts: Sequence[str]) -> Look:
    def look() -> dict[str, Facts]:
        mail, aside = index.read_with_aside(mail_index, accounts)
        replied = labels.reply_times(mail)
        facts = {
            str(m.message_id): frozenset(
                name
                for name, on in (
                    ("there", True),
                    ("inbox", m.inbox),
                    ("read", m.read),
                    ("flagged", m.flagged),
                    ("answered", m.answered),
                    ("replied", m.message_id in replied),
                )
                if on
            )
            for m in mail
            if not m.sent
        }
        return facts | {str(number): frozenset({place}) for number, place in aside.items()}

    return look


def _say(text: str) -> None:
    subprocess.run(["/usr/bin/say", text], check=True)  # noqa: S603 - fixed words


async def _seen(since: float, until: float) -> list[Sighting]:
    password = os.environ.get(PASSWORD_ENV)
    if not password:
        raise Refused(f"{PASSWORD_ENV} is not set (run through fnox exec)")
    async with schaumbett(password) as ask:
        return await read(ask, since, until)


def _main(args: Sequence[str]) -> object:
    if args == ["subjects"]:
        return subjects()
    home = default_dir().parent / "email"
    private_dir(home)
    listed = home / "accounts"
    accounts = sorted(set(listed.read_text().split())) if listed.exists() else []
    if not accounts:
        raise Refused("no accounts are listed, so nothing is read")
    mail_index = index.default_path()
    if args == ["check"]:
        return {"test messages found": len(receiving(mail_index, accounts, subjects())[1])}
    match args:
        case ["openings" | "repeat" | "actions" as kind, client]:
            allowed = ACTIONS if kind == "actions" else get_args(Client.__value__)
            if client not in allowed:
                raise Refused(f"{kind} knows these clients: {', '.join(allowed)}")
            account, keys = receiving(mail_index, accounts, needed(kind, client))
            path = _log(home, kind, client)
            look = _look(mail_index, [account])
            run(path, client, kind, keys, look, say=_say, account=account)
            return {"held": f"{kind}, {client}"}
        case ["score" | "score-repeat" as which, client]:
            path = _log(home, "openings" if which == "score" else "repeat", client)
            _watched(path)
            since, until = span(path)
            if time.time() < until + LAG_S:
                raise Refused("its last events may not have arrived yet; wait two minutes")
            sightings = asyncio.run(_seen(since, until))
            account = _finished(path)[0]["account"]
            return result(path, sightings, received(index.read(mail_index, [account])))
        case ["key" | "key-repeat" as which, client]:
            path = _log(home, "openings" if which == "key" else "repeat", client)
            _watched(path)
            return {"corrected": corrected(path)}
        case ["delays", client]:
            return delays(_log(home, "actions", client))
    raise Refused(
        "usage: session subjects|check|openings|repeat|actions|key|key-repeat|score|score-repeat|"
        "delays [client]"
    )


def _watched(path: Path) -> None:
    if not any(x["what"] == "end" for x in _finished(path)):
        raise Refused("the index is still being watched, so the key is not final")


def _log(home: Path, kind: str, client: str) -> Path:
    if client not in {*get_args(Client.__value__), *ACTIONS}:
        raise Refused("there is no such client")
    directory = home / "session"
    private_dir(directory)
    return directory / f"{kind}-{client.replace(' ', '-')}.jsonl"


def main(argv: Sequence[str] | None = None) -> int:
    try:
        found = _main(list(sys.argv[1:] if argv is None else argv))
    except (Refused, Incomplete, IndexChanged) as exc:  # none of these quotes a value
        print(f"ypka: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # the type only: a message can quote the mail (NFR-005)
        print(f"ypka: the session failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
