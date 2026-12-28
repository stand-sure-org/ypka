"""What needs attention on GitHub (D15), from page to page: a new thing is named, and what an
earlier page has named is a count until it is gone."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from html import escape
from pathlib import Path
from typing import Any

Place = tuple[str, str]
"""A repository, and one of ``WHAT``."""
Id = tuple[str, str, str]

WHAT = {
    "main": ("failing check", "failing checks", "actions"),
    "secret": ("secret alert", "secret alerts", "security/secret-scanning"),
    "dependabot": ("Dependabot alert", "Dependabot alerts", "security/dependabot"),
    "code": ("code scanning alert", "code scanning alerts", "security/code-scanning"),
}
"""In order of urgency: one, many, and where GitHub lists them."""
LEVELS = ("critical", "high", "error", "")
NAMED = 5
"""New things named for one repository. The rest are counted."""


@dataclass(frozen=True, slots=True)
class Alert:
    repo: str
    what: str
    key: str
    title: str
    level: str
    url: str

    @property
    def id(self) -> Id:
        return self.repo, self.what, self.key


@dataclass(slots=True)
class Attention:
    alerts: list[Alert] = field(default_factory=list)
    unread: set[Place] = field(default_factory=set)
    off: list[Place] = field(default_factory=list)
    """Not turned on in that repository."""
    before: set[Id] = field(default_factory=set)
    """What earlier pages have named."""

    def new(self, a: Alert) -> bool:
        return a.id not in self.before

    def named(self) -> list[Alert]:
        """The new ones that this page has room for. The others are still new on the next."""
        room = Counter({a.repo: NAMED for a in self.alerts})
        out = []
        for a in sorted(self.alerts, key=_urgency):
            if self.new(a) and room[a.repo]:
                room[a.repo] -= 1
                out.append(a)
        return out


def seen(pages: Path) -> set[Id]:
    """From the last page that knew. A time would not do: what is old on GitHub is still new here
    on the day a token may first see it."""
    for path in sorted(pages.glob("*.json"), reverse=True) if pages.is_dir() else ():
        try:
            return {(r, w, k) for r, w, k in json.loads(path.read_text())["attention"]["seen"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return set()


def record(a: Attention | None) -> dict[str, Any] | None:
    """None: not known. What could not be read this time is still remembered."""
    if a is None:
        return None
    there = {x.id for x in a.alerts}
    kept = {i for i in a.before if i in there or i[:2] in a.unread}
    return {
        "seen": sorted(kept | {x.id for x in a.named()}),
        "alerts": [asdict(x) | {"new": a.new(x)} for x in a.alerts],
    }


def section(a: Attention) -> list[str]:
    """One line for each repository, those with something new first."""
    out = ["<h2>Needs attention on GitHub</h2>"]
    if not a.alerts:
        return [*out, "<p>None found in what could be read.</p>"]
    by_repo: dict[str, list[Alert]] = {}
    for alert in sorted(a.alerts, key=_urgency):
        by_repo.setdefault(alert.repo, []).append(alert)
    named = a.named()
    lines = []
    for repo, alerts in by_repo.items():
        new = [x for x in alerts if a.new(x)]
        lines.append(
            (not new, repo.split("/")[-1], _line(new, [x for x in new if x in named], alerts))
        )
    return [*out, "<ul>", *(f"<li>{text}</li>" for *_, text in sorted(lines)), "</ul>"]


def _urgency(a: Alert) -> tuple[int, int]:
    level = LEVELS.index(a.level) if a.level in LEVELS else len(LEVELS)
    return list(WHAT).index(a.what), level


def _line(new: Sequence[Alert], named: Sequence[Alert], alerts: Sequence[Alert]) -> str:
    repo = alerts[0].repo
    parts = []
    if new:
        words = [
            f"{WHAT[x.what][0]}{f' ({escape(x.level)})' if x.level else ''} "
            f'“<a href="{escape(x.url)}">{escape(x.title)}</a>”'
            for x in named
        ]
        if len(new) > len(named):
            words.append(f"{len(new) - len(named)} more new")
        parts.append(f"new: {'; '.join(words)}.")
    if old := Counter(x.what for x in alerts if x not in new):
        counts = [
            f'<a href="https://github.com/{escape(repo)}/{WHAT[w][2]}">{n} {WHAT[w][n > 1]}</a>'
            for w, n in old.items()
        ]
        parts.append(f"Named before: {', '.join(counts)}.")
    return f"<strong>{escape(repo.split('/')[-1])}</strong>: {' '.join(parts)}"


def not_on(a: Attention) -> str:
    """For the page's coverage, or empty."""
    names = {"main": "checks", "secret": "secret scanning", "dependabot": "Dependabot alerts"}
    counts = count(a.off, names | {"code": "code scanning"})
    return f"Not turned on, by number of repositories: {counts}." if counts else ""


def missing(unread: Sequence[Place], whys: str) -> str:
    counts = count(unread, {what: many for what, (_, many, _) in WHAT.items()})
    return f"What needs attention on GitHub is incomplete{whys}. Repositories not read: {counts}."


def count(places: Sequence[Place], names: Mapping[str, str]) -> str:
    found = Counter(what for _, what in places)
    return ", ".join(f"{names[w]} in {found[w]}" for w in WHAT if found[w])
