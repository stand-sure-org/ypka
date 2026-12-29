"""The page, written by code from the items (DESIGN 1). Everything in it is escaped: titles and
the models' words both come from the screen, which may show anything."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from html import escape

from ypka.digest.attention import Attention, not_on, section
from ypka.digest.config import OTHER
from ypka.digest.group import PAGE_TITLE, Group
from ypka.digest.items import Item, Ref
from ypka.prep.brief import Brief

SECTIONS = (
    ("waiting on you", "Waiting on you"),
    ("done", "Review pass: done"),
    ("decided", "Decided"),
    ("open", "Still open"),
)
NONE = "None found in what was captured."
UNMENTIONED = 5

_STYLE = """
:root { color-scheme: light dark }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 46rem; margin: 2rem auto; padding: 0 1rem }
h1 { font-size: 1.5rem } h2 { font-size: 1.2rem; margin-top: 2rem } h3 { font-size: 1rem }
li { margin: .35rem 0 } small, .doubt { opacity: .75 } .doubt { font-style: italic }
.brief { margin: .2rem 0 .8rem 1rem; font-size: .9rem }
.problems { border-left: 4px solid #c60; padding-left: 1rem }
"""


@dataclass(frozen=True, slots=True)
class Digest:
    made: datetime
    writer: str
    checker: str
    start_ms: int
    end_ms: int
    items: list[Item]
    groups: list[Group]
    gaps: Sequence[tuple[int, int]] = ()
    problems: Sequence[str] = ()
    """What failed, in plain words."""
    cut: int = 0
    minor: int = 0
    quiet: Sequence[Item] = ()
    """Pending items from earlier pages that this one lists for the last time."""
    attention: Attention | None = None
    """None: GitHub was not asked, or did not answer."""
    briefs: Mapping[str, Brief] = field(default_factory=dict)
    """By the pull request's address."""

    def numbered(self) -> list[tuple[str, Item]]:
        """In page order, each with the id that marks it on this page."""
        minutes: defaultdict[str, float] = defaultdict(float)
        by_id = {g.id: g for g in self.groups}
        for project in {i.project for i in self.items}:
            used = {s for i in self.items if i.project == project for s in i.sources}
            minutes[project] = sum(by_id[s].minutes for s in used if s in by_id)
        kinds = [kind for kind, _ in SECTIONS]

        def place(i: Item) -> tuple[int, bool, float, str, str]:
            p = i.project
            return kinds.index(i.kind), p == OTHER, -minutes[p], p, i.hour

        return [(f"d{n}", i) for n, i in enumerate(sorted(self.items, key=place), 1)]


def when(ms: int, tz: tzinfo | None = None) -> str:
    return datetime.fromtimestamp(ms / 1000, tz).strftime("%a %H:%M")


def render(d: Digest, tz: tzinfo | None = None) -> str:
    title = f"{PAGE_TITLE} {d.made:%Y-%m-%d %H:%M}"
    out = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'\">",
        '<meta name="referrer" content="no-referrer">',
        f"<title>{title}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{title}</h1>",
        f"<p><small>{when(d.start_ms, tz)} to {when(d.end_ms, tz)}. Written on this Mac by "
        f"{escape(d.writer)}, checked by {escape(d.checker)}. “Check this” means the checker "
        "could not fully confirm it.</small></p>",
    ]
    if d.problems:
        rows = "".join(f"<li>{escape(p)}</li>" for p in d.problems)
        out.append(f'<div class="problems"><strong>Problems</strong><ul>{rows}</ul></div>')
    numbered = d.numbered()
    briefs = dict(d.briefs)
    for kind, heading in SECTIONS:
        out.append(f"<h2>{heading}</h2>")
        rows = [(n, i) for n, i in numbered if i.kind == kind]
        if not rows:
            out.append(f"<p>{NONE}</p>")
        out += _by_project([(n, i) for n, i in rows if not i.carried], briefs)
        if earlier := [(n, i) for n, i in rows if i.carried]:
            out.append("<p><strong>From earlier pages</strong></p>")
            out += _by_project(earlier, briefs)
        if d.attention and kind == "waiting on you":
            out += section(d.attention)
    if d.quiet:
        out.append("<h2>Gone quiet</h2><p>Pending, but with no sign for a week. Not repeated.</p>")
        rows = "".join(f"<li>{escape(i.project)}: {_named(i.text, i.refs)}</li>" for i in d.quiet)
        out.append(f"<ul>{rows}</ul>")
    out += _coverage(d, tz)
    out.append("</body></html>\n")
    return "\n".join(out)


def _by_project(rows: Sequence[tuple[str, Item]], briefs: dict[str, Brief]) -> list[str]:
    """Takes each brief that it shows out of ``briefs``, so that none is on the page twice."""
    out = []
    for project in dict.fromkeys(i.project for _, i in rows):
        out.append(f"<h3>{escape(project)}</h3><ul>")
        for number, item in rows:
            if item.project == project:
                refs = item.named().values() if item.kind == "waiting on you" else ()
                mine = [b for r in refs if (b := briefs.pop(r.url, None))]
                out.append(_row(number, item, "".join(_brief(b) for b in mine)))
        out.append("</ul>")
    return out


def _row(number: str, i: Item, briefs: str) -> str:
    doubt = ""
    if i.from_github:
        pass
    elif i.verdict is None:
        doubt += ' <span class="doubt">⚠︎ not checked</span>'
    elif i.verdict != "supported":
        doubt += ' <span class="doubt">⚠︎ check this</span>'
    if s := i.settled_by:
        sure = "probably settled, not repeated;" if i.over else "maybe settled"
        doubt += f' <span class="doubt">{sure} at {s.hour[-2:]}:00: {escape(s.text)}</span>'
    if i.follow_up:
        doubt += " <strong>You asked to follow this up.</strong>"
    if i.since:
        doubt += f" <small>(since {escape(i.since)}:00)</small>"
    if i.was:
        words = "; ".join(f"“{_named(w, i.refs)}”" for w in i.was)
        doubt += f" <small>Earlier: {words}</small>"
    return f'<li id="{number}">{_named(i.text, i.refs)} <small>{number}</small>{doubt}{briefs}</li>'


def _brief(b: Brief) -> str:
    def why(part: str) -> str:
        return f" ({b.missing[part]})" if part in b.missing else ""

    changes = f"<strong>Changes</strong>, by {escape(b.writer)}, not checked: {escape(b.changes)}"
    if not b.changes:
        changes = f"<strong>Changes:</strong> no summary ({escape(b.no_changes)})"
    checks = b.checks + (f": {', '.join(b.failed)}" if b.failed else "")
    if b.checks == "unknown":
        checks = f"not known{why('checks')}"
    review = f"not known{why('reviews')}" if b.review == "unknown" else b.review
    review += f", {b.remarks} remark{'' if b.remarks == 1 else 's'}" if b.remarks else ""
    review += f", remarks not all read{why('remarks')}" if "remarks" in b.missing else ""
    rows = [
        changes,
        f"<strong>Checks:</strong> {escape(checks)}. <strong>Review:</strong> {escape(review)}.",
    ]
    if b.not_read:
        more = f" and {len(b.not_read) - 3} more" if len(b.not_read) > 3 else ""
        rows.append(f"The summary leaves out {escape(', '.join(b.not_read[:3]))}{more}.")
    if "files" in b.missing:
        rows.append(f"Its files could not all be read{escape(why('files'))}.")
    return f'<div class="brief">{"<br>".join(rows)}</div>'


def _named(text: str, refs: Mapping[int, Ref]) -> str:
    """An item's words, with the first mention of each named number replaced by its name."""
    out: list[str] = []
    named: set[int] = set()
    at = 0
    for m in re.finditer(r"(?:\b(?:PRs?|pull requests?|issues?) )?#(\d+)\b", text, re.I):
        num = int(m[1])
        if num in named or not (ref := refs.get(num)):
            continue
        named.add(num)
        link = f'<a href="{escape(ref.url)}">{escape(ref.repo)} #{num}</a>'
        link += f", {escape(ref.state)}" if ref.state else ""
        out += [escape(text[at : m.start()]), f"“{escape(ref.title)}” ({link})"]
        at = m.end()
    return "".join([*out, escape(text[at:])])


def _coverage(d: Digest, tz: tzinfo | None) -> list[str]:
    rows = [
        f"{len({g.hour for g in d.groups})} hours with activity, "
        f"{sum(g.minutes for g in d.groups):.0f} active minutes."
    ]
    rows += [
        f"{when(a, tz)} to {when(b, tz)}: nothing captured, or it had expired." for a, b in d.gaps
    ]
    if d.cut:
        rows.append(f"{d.cut} windows had more text than the writer was shown.")
    if d.minor:
        rows.append(f"{d.minor} finished or decided notes were left out as minor.")
    if d.attention and (off := not_on(d.attention)):
        rows.append(off)
    out = ["<h2>Coverage</h2><ul>", *(f"<li>{escape(r)}</li>" for r in rows), "</ul>"]
    by_id = {g.id: g for g in d.groups}
    used = {(g.app, g.title) for i in d.items for s in i.sources if (g := by_id.get(s))}
    unused: defaultdict[tuple[str, str], float] = defaultdict(float)
    for g in d.groups:
        if (g.app, g.title) not in used:
            unused[g.app, g.title] += g.minutes
    if unused:
        out.append("<p>Longest activity that no item mentions:</p><ul>")
        for (app, name), minutes in sorted(unused.items(), key=lambda x: -x[1])[:UNMENTIONED]:
            out.append(f"<li>{escape(app)}: {escape(name[:200])}, {minutes:.0f} min</li>")
        out.append("</ul>")
    return out
