"""One pull request, with what a person would look at before deciding on it. Where its checks and
reviews stand is worked out here, from GitHub's data, so that no model has to."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, TypedDict

from ypka.github.api import MAX_PAGES, PER_PAGE, GitHub, NoAnswer, State, clean, state_of

EMPTY = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
"""Git's name for a file with nothing in it."""

Checks = Literal["passed", "failed", "running", "none", "unknown"]
Review = Literal["approved", "approved an earlier commit", "asks for changes", "none", "unknown"]


class File(TypedDict):
    path: str
    status: str
    patch: str
    shown: bool
    """False when GitHub does not show the change: it is too large, or not text."""


class Remark(TypedDict):
    author: str
    path: str
    """The file it is about, or empty."""
    text: str


class Pull(TypedDict):
    repo: str
    number: int
    title: str
    body: str
    head: str
    """The commit that all of this is about."""
    state: State
    files: list[File]
    checks: Checks
    failed: list[str]
    review: Review
    remarks: list[Remark]
    missing: dict[str, str]
    """What could not be read (files, checks, reviews, remarks), and why."""


class Read(TypedDict):
    pull: Pull | None
    why: str


def read_pull(github: GitHub, repo: str, number: int) -> Read:
    at = f"pulls/{int(number)}"
    try:
        doc = github.get(repo, at)
        head, total = str(doc["head"]["sha"]), int(doc["changed_files"])
    except NoAnswer as exc:
        return Read(pull=None, why=str(exc))
    except (KeyError, TypeError, ValueError):
        return Read(pull=None, why="not an answer")
    missing: dict[str, str] = {}

    def part[T](name: str, read: Callable[[], T], otherwise: T) -> T:
        try:
            return read()
        except NoAnswer as exc:
            why = str(exc)
        except (KeyError, TypeError, AttributeError):
            why = "not an answer"
        # Remarks are read in two parts, and both can fail.
        if name in missing and missing[name] != why:
            why = f"{missing[name]}; {why}"
        missing[name] = why
        return otherwise

    files = part(
        "files", lambda: [_file(f) for f in github.rows(repo, f"{at}/files", "filename")], []
    )
    if "files" not in missing and len(files) < total:
        missing["files"] = f"only {len(files)} of {total}"
    unknown: tuple[Checks, list[str]] = ("unknown", [])
    checks, failed = part("checks", lambda: _checks(github, repo, head), unknown)
    reviews = part("reviews", lambda: github.rows(repo, f"{at}/reviews", "id"), None)
    lines = part("remarks", lambda: github.rows(repo, f"{at}/comments", "id"), [])
    talk = part("remarks", lambda: github.rows(repo, f"issues/{int(number)}/comments", "id"), [])
    remarks = [_remark(r) for r in [*(reviews or []), *lines, *talk] if r.get("body")]
    return Read(
        pull=Pull(
            repo=repo,
            number=number,
            title=clean(doc.get("title")),
            body=str(doc.get("body") or ""),
            head=head,
            state=state_of(doc, bool(doc.get("merged_at"))),
            files=files,
            checks=checks,
            failed=failed,
            review="unknown" if reviews is None else _review(reviews, head),
            remarks=remarks,
            missing=missing,
        ),
        why="",
    )


def _file(row: dict[str, Any]) -> File:
    patch = row.get("patch")
    return File(
        path=clean(row["filename"]),
        status=str(row["status"]),
        patch=str(patch or ""),
        # A file that is empty, or was only moved, has no patch and hides nothing.
        shown=patch is not None
        or (not row["changes"] and (row["status"] == "renamed" or row.get("sha") == EMPTY)),
    )


def _checks(github: GitHub, repo: str, head: str) -> tuple[Checks, list[str]]:
    """GitHub's workflows, each by its last run on this commit that was not skipped. A push and a
    pull request can both start one, and each run counts. Any end that
    is not a success counts as a failure, also one that is new to this code."""
    runs: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        query = f"actions/runs?head_sha={head}&per_page={PER_PAGE}&page={page}"
        rows = github.get(repo, query)["workflow_runs"]
        runs += rows
        if len(rows) < PER_PAGE:
            break
    else:
        # One that was not read may have failed. If the last page was just full there is none, but
        # that is not known.
        raise NoAnswer(f"more than {len(runs)} runs")
    last: dict[tuple[int, str], dict[str, Any]] = {}
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        if run["conclusion"] not in ("skipped", "neutral"):
            last.setdefault((run["workflow_id"], run["event"]), run)
    ended = [r for r in last.values() if r["status"] == "completed"]
    if failed := [clean(r["name"]) for r in ended if r["conclusion"] != "success"]:
        return "failed", failed
    if len(ended) < len(last):
        return "running", []
    return ("passed" if last else "none"), []


def _review(rows: list[dict[str, Any]], head: str) -> Review:
    """By each reviewer's last verdict. A comment is not one, and takes none back."""
    last: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: str(r.get("submitted_at") or "")):
        if row.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            last[_who(row)] = row
    verdicts = {r["state"] for r in last.values()}
    if "CHANGES_REQUESTED" in verdicts:
        return "asks for changes"
    if "APPROVED" not in verdicts:
        return "none"
    now = any(r["state"] == "APPROVED" and r.get("commit_id") == head for r in last.values())
    return "approved" if now else "approved an earlier commit"


def _remark(row: dict[str, Any]) -> Remark:
    return Remark(author=_who(row), path=clean(row.get("path")), text=str(row["body"]))


def _who(row: dict[str, Any]) -> str:
    return clean((row.get("user") or {}).get("login"))
