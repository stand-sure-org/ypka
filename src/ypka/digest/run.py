"""One page from the saved events. The events go only once the page is safely on disk."""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from ypka.digest import attention, briefs, carry, items, marks, notes
from ypka.digest.facts import Facts, GitHubFacts
from ypka.digest.group import Group, gaps, group
from ypka.digest.model import Model
from ypka.digest.page import Digest, render
from ypka.digest.store import Store, private_dir
from ypka.prep.brief import Brief, brief

KEEP_PAGES_S = 30 * 86_400
"""A page outlives the captured text it came from, so it has a limit too (DECISION Q4)."""


class NothingRead(RuntimeError):
    """The writer gave no usable reply for any window."""


@dataclass(frozen=True, slots=True)
class Result:
    path: Path
    kinds: Counter[str]
    used: int
    held: int
    """Events that wait for the next page, because their window could not be read."""


def make(
    store: Store,
    directory: Path,
    projects: Sequence[str],
    writer: Model,
    checker: Model,
    *,
    now: datetime,
    tz: tzinfo | None = None,
    problems: Sequence[str] = (),
    github: GitHubFacts | None = None,
) -> Result | None:
    """None when nothing is saved. Raises, with every event kept, when a model is down."""
    events = store.events()
    groups = group(events, tz)
    if not groups:
        return None
    noted = notes.write(groups, writer, projects, tz)
    if len(noted.failed) == len(groups):
        raise NothingRead("the writer gave no usable reply, so no page was written")
    pages = directory / "pages"
    marked = marks.latest(directory)
    loaded, unread = carry.load(pages, marked)
    lost, all_lost = carry.lost(pages, marked, loaded)
    if lost:
        unread.append(f"{lost} thing(s) you asked to follow up are on no page that can be read.")
    if marked is None:
        unread.append("Your marks could not be read, so what you marked may be on this page again.")
    earlier, quiet = carry.split_quiet(loaded, now.astimezone(tz))
    merged = items.merge(noted.notes, writer)
    carry.join(merged.items, earlier, writer)
    unsettled = items.find_settled(merged.items, noted.notes, writer)
    items.confirm(merged.items, writer)
    items.check(merged.items, groups, checker, tz)
    # After the check: the checker judges what the screen showed, and GitHub has the last word.
    facts = Facts()
    if github:
        asked = items.wanted(merged.items, groups, github.repositories)
        asked += carry.wanted(merged.items, github.repositories)
        facts = github.facts(list(dict.fromkeys(asked)))
    items.add_names(merged.items, groups, projects, facts.known)
    carry.refresh(merged.items, facts.known, projects)
    items.settle(merged.items)
    items.add_awaiting(merged.items, facts.awaiting, projects)

    if facts.attention:
        facts.attention.before = attention.seen(pages)

    written: dict[str, Brief] = {}
    if github and (waiting := briefs.waiting(merged.items, github.repositories)):
        read, unread_pulls = github.pulls(list(dict.fromkeys(waiting.values())))
        facts.problems += unread_pulls
        # The checker's model, since it was as good as any at this and the fastest.
        by_key = {key: brief(pull, checker) for key, pull in read.items()}
        written = {url: by_key[key] for url, key in waiting.items() if key in by_key}

    private_dir(pages)
    start = _last_end(pages)
    if start is None:
        start = events[0].ts_ms
    # To the last event, not to now: SeeSaw may hold later ones that were not collected yet.
    end = max(start, events[-1].ts_ms)
    digest = Digest(
        made=now.astimezone(tz),
        writer=writer.name,
        checker=checker.name,
        start_ms=min(start, events[0].ts_ms),
        end_ms=end,
        items=merged.items,
        groups=groups,
        gaps=gaps(events, start, end),
        problems=[*facts.problems, *problems, *unread, *_problems(noted.failed, merged, unsettled)],
        cut=len(noted.cut),
        minor=merged.minor,
        quiet=quiet,
        attention=facts.attention,
        briefs=written,
    )
    path = pages / f"{digest.made:%Y-%m-%d-%H%M%S}.html"
    _write(
        {path: render(digest, tz), path.with_suffix(".json"): _record(digest, path.stem, all_lost)}
    )
    held = {i for g in noted.failed for i in g.event_ids}
    used = [e.id for e in events if e.id not in held]
    store.delete(used)
    _prune(pages, now.timestamp() - KEEP_PAGES_S)
    return Result(path, Counter(i.kind for i in merged.items), len(used), len(held))


def _problems(failed: Sequence[Group], merged: items.Merged, unsettled: int) -> list[str]:
    out = [
        f"{hour}:00: {n} window(s) could not be read. They will be tried again for the next page."
        for hour, n in Counter(g.hour for g in failed).items()
    ]
    if merged.failed:
        names = ", ".join(merged.failed)
        out.append(f"Notes could not be merged, so a thing may be listed twice: {names}.")
    if unsettled:
        out.append(f"{unsettled} open item(s) could not be compared with later notes.")
    if unchecked := sum(
        i.verdict is None and not (i.from_github or i.carried) for i in merged.items
    ):
        out.append(f"{unchecked} item(s) could not be checked.")
    return out


def _record(d: Digest, page: str, lost: Sequence[str]) -> str:
    """The items as data, for the review pass and for agents. No captured line is in it."""
    rows: list[dict[str, Any]] = [
        {
            "id": number,
            "key": i.key or f"{page}/{number}",
            "follow_up": i.follow_up,
            "project": i.project,
            "kind": i.kind,
            "hour": i.hour,
            "text": i.text,
            "verdict": i.verdict,
            "maybe_settled_by": i.settled_by.text if i.settled_by else None,
            "probably_settled": i.over,
            "maybe_settled_at": i.settled_by.hour if i.settled_by else None,
            "from_github": i.from_github,
            "since": i.since,
            "carried": i.carried,
            "was": i.was,
            "refs": [
                {
                    "number": n,
                    "repo": r.repo,
                    "title": r.title,
                    "url": r.url,
                    "state": r.state,
                    "brief": asdict(d.briefs[r.url]) if r.url in d.briefs else None,
                }
                for n, r in i.refs.items()
            ],
        }
        for number, i in d.numbered()
    ]
    doc = {
        "start_ms": d.start_ms,
        "end_ms": d.end_ms,
        "problems": list(d.problems),
        "gaps": d.gaps,
        "lost_follow_ups": list(lost),
        "gone_quiet": [i.text for i in d.quiet],
        "attention": attention.record(d.attention),
        "items": rows,
    }
    return json.dumps(doc, ensure_ascii=False, indent=1)


def _last_end(pages: Path) -> int | None:
    """Where the last page ended, so that the time since then is accounted for."""
    for path in sorted(pages.glob("*.json"), reverse=True):
        try:
            end = json.loads(path.read_text())["end_ms"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(end, int):
            return end
    return None


def _write(files: dict[Path, str]) -> None:
    """All of them, on disk, or none."""
    temps = {path: path.with_name(f".{path.name}.tmp") for path in files}
    done: list[Path] = []
    try:
        for path, text in files.items():
            temps[path].unlink(missing_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(os.open(temps[path], flags, 0o600), "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
        for path, temp in temps.items():
            os.replace(temp, path)
            done.append(path)
        fd = os.open(next(iter(files)).parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        for path in [*temps.values(), *done]:
            path.unlink(missing_ok=True)
        raise


def _prune(pages: Path, before: float) -> None:
    for path in pages.iterdir():
        ours = path.suffix in (".html", ".json", ".tmp")
        if ours and path.stat().st_mtime < before:
            path.unlink()
