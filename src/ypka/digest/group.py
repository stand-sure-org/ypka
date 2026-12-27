"""Groups: one window in one hour, with only the lines not already seen in that app (DESIGN 2)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from itertools import pairwise

from ypka.digest.store import HOUR_MS, Event

PAGE_TITLE = "ypka digest"
"""The digest's own window: SeeSaw captures the screen, so an open page would feed the next."""
MAX_GAP_MIN = 3.0
"""An event counts until the next one, but no longer: after that the owner was likely away."""
LAST_MIN = 0.5
LINE_MIN, LINE_MAX = 12, 400
MISSING_MS = HOUR_MS

_GLYPHS = re.compile(r"^[^\w\[(/~]+")
"""A leading spinner or status mark, which changes while the window stays the same."""
_CLOCK = re.compile(
    r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\b\d+(?:\.\d+)?(?:ms|s|m|h|%|k)(?![\w])", re.IGNORECASE
)
"""Times, durations, percentages and token counts tick on an otherwise unchanged line. Other
numbers matter: "merged #61" and "merged #62" are two results."""


@dataclass(slots=True)
class Group:
    id: int
    hour: str
    app: str
    title: str
    url: str
    start_ms: int
    end_ms: int
    minutes: float = 0.0
    events: int = 0
    lines: list[str] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)


def group(events: Sequence[Event], tz: tzinfo | None = None) -> list[Group]:
    """``events`` in time order; hours are local (``tz`` is for tests)."""
    groups: dict[tuple[str, str, str], Group] = {}
    seen: defaultdict[str, set[str]] = defaultdict(set)
    for i, ev in enumerate(events):
        title = _GLYPHS.sub("", ev.title).strip()
        if title.startswith(PAGE_TITLE):
            continue
        hour = datetime.fromtimestamp(ev.ts_ms / 1000, tz).strftime("%Y-%m-%d %H")
        key = (hour, ev.app, title)
        if key not in groups:
            url = ev.url.split("?")[0].split("#")[0]
            groups[key] = Group(len(groups) + 1, hour, ev.app, title, url, ev.ts_ms, ev.ts_ms)
        g = groups[key]
        after = events[i + 1].ts_ms - ev.ts_ms if i + 1 < len(events) else LAST_MIN * 60_000
        g.minutes += min(after / 60_000, MAX_GAP_MIN)
        g.events += 1
        g.event_ids.append(ev.id)
        g.end_ms = ev.ts_ms
        for raw in ev.text.splitlines():
            line = re.sub(r"[ \t]{2,}", " ", raw).strip(" \t│|")
            mark = _CLOCK.sub("#", line)
            if len(line) >= LINE_MIN and mark not in seen[ev.app]:
                seen[ev.app].add(mark)
                g.lines.append(line[:LINE_MAX])
    return list(groups.values())


def gaps(events: Sequence[Event], start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    """Stretches of an hour or more with no event, to be named on the page. The Mac may have been
    idle, locked or off: the events cannot tell which."""
    times = [start_ms, *(e.ts_ms for e in events if start_ms <= e.ts_ms <= end_ms), end_ms]
    return [(a, b) for a, b in pairwise(times) if b - a >= MISSING_MS]
