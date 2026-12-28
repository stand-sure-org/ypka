"""What needs attention in a repository: a failing main branch, secret alerts, and serious
Dependabot and code scanning alerts. Only the fields named here leave this module."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal, TypedDict
from urllib.parse import quote

from ypka.github.api import AT_ONCE, PER_PAGE, GitHub, NoAnswer, NotOn, clean

What = Literal["main", "secret", "dependabot", "code"]

RUNS_OF = ("push", "schedule", "workflow_dispatch")
"""A comment or an issue can start a workflow on the main branch too, without checking it."""
FAILED = ("failure", "timed_out", "startup_failure")
SERIOUS = ("critical", "high")


class Place(TypedDict):
    repo: str
    what: What


class Alert(Place):
    key: str
    """Tells it from the repository's others of the same sort, on any day."""
    title: str
    level: str
    """critical, high, error, or empty."""
    url: str


class Unread(Place):
    why: str


class Attention(TypedDict):
    alerts: list[Alert]
    unread: list[Unread]
    off: list[Place]
    """Not turned on, or never run, by GitHub's account. Nothing is known there either."""


def attention(github: GitHub, repos: Sequence[str]) -> Attention:
    with ThreadPoolExecutor(AT_ONCE) as pool:
        each = list(pool.map(lambda repo: _one(github, repo), repos))
    return Attention(
        alerts=[a for one in each for a in one["alerts"]],
        unread=[u for one in each for u in one["unread"]],
        off=[o for one in each for o in one["off"]],
    )


def _one(github: GitHub, repo: str) -> Attention:
    out = Attention(alerts=[], unread=[], off=[])
    try:
        doc = github.get(repo)
        if not isinstance(doc, dict) or not isinstance(doc.get("default_branch"), str):
            raise NoAnswer("not an answer")
    except NoAnswer as exc:
        out["unread"] = [Unread(repo=repo, what=what, why=str(exc)) for what in _READ]
        return out
    if doc.get("archived"):
        return out
    for what, read in _READ.items():
        try:
            found = read(github, repo, doc["default_branch"])
        except NotOn:
            out["off"].append(Place(repo=repo, what=what))
        except NoAnswer as exc:
            out["unread"].append(Unread(repo=repo, what=what, why=str(exc)))
        except (KeyError, TypeError, AttributeError):
            out["unread"].append(Unread(repo=repo, what=what, why="not an answer"))
        else:
            out["alerts"] += found
            if what == "dependabot" and len(found) >= PER_PAGE:
                out["unread"].append(Unread(repo=repo, what=what, why=f"only the first {PER_PAGE}"))
    return out


def _main(github: GitHub, repo: str, branch: str) -> list[Alert]:
    """Each workflow by its last run that decided something: a cancelled run mends nothing."""
    runs: list[dict[str, Any]] = []
    for event in RUNS_OF:
        query = f"branch={quote(branch, safe='')}&event={event}&status=completed"
        runs += github.get(repo, f"actions/runs?{query}&per_page={PER_PAGE}")["workflow_runs"]
    last: dict[int, dict[str, Any]] = {}
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        if run["conclusion"] in (*FAILED, "success"):
            last.setdefault(run["workflow_id"], run)
    failed = [r for r in last.values() if r["conclusion"] in FAILED]
    if not failed:
        return []
    # The last run of a workflow that was removed stays failed for ever.
    flows = github.get(repo, f"actions/workflows?per_page={PER_PAGE}")["workflows"]
    active = {w["id"] for w in flows if w["state"] == "active"}
    return [
        _alert(repo, "main", r["workflow_id"], r["name"], "", f"actions/runs/{int(r['id'])}")
        for r in failed
        if r["workflow_id"] in active
    ]


def _secret(github: GitHub, repo: str, branch: str) -> list[Alert]:
    """GitHub is asked to leave the secret itself out, and it would not be copied."""
    rows = github.rows(repo, "secret-scanning/alerts?state=open&hide_secret=true")
    return [
        _alert(repo, "secret", n := r["number"], r["secret_type_display_name"], "", _at(n))
        for r in rows
    ]


def _dependabot(github: GitHub, repo: str, branch: str) -> list[Alert]:
    """One page: this list has no numbered ones."""
    query = f"state=open&severity={','.join(SERIOUS)}&per_page={PER_PAGE}"
    out = []
    for r in github.get(repo, f"dependabot/alerts?{query}"):
        about = r["security_advisory"]
        title = f"{r['dependency']['package']['name']}: {about['summary']}"
        n = r["number"]
        out.append(_alert(repo, "dependabot", n, title, about["severity"], _at(n, "dependabot")))
    return out


def _code(github: GitHub, repo: str, branch: str) -> list[Alert]:
    """By the security level where there is one. "severity" is another scale: CodeQL calls a high
    one a warning, and some tools call a low one an error."""
    out = []
    for r in github.rows(repo, "code-scanning/alerts?state=open"):
        rule = r["rule"]
        level = rule.get("security_severity_level") or rule.get("severity")
        if level in (*SERIOUS, "error"):
            title = rule.get("description") or rule.get("name") or ""
            n = r["number"]
            out.append(_alert(repo, "code", n, title, level, _at(n, "code-scanning")))
    return out


_READ: dict[What, Callable[[GitHub, str, str], list[Alert]]] = {
    "main": _main,
    "secret": _secret,
    "dependabot": _dependabot,
    "code": _code,
}


def _at(number: int, sort: str = "secret-scanning") -> str:
    return f"security/{sort}/{int(number)}"


def _alert(repo: str, what: What, key: int, title: str, level: str, path: str) -> Alert:
    return Alert(
        repo=repo,
        what=what,
        key=str(int(key)),
        title=clean(title),
        level=level if level in (*SERIOUS, "error") else "",
        url=f"https://github.com/{repo}/{path}",
    )
