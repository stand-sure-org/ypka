"""GitHub's REST API, read-only: this module sends GET and nothing else, with a token of its own."""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal, TypedDict

BASE = "https://api.github.com"
TOKEN_ENV = "YPKA_GITHUB_TOKEN"  # noqa: S105 - the variable's name
"""``YPKA_GITHUB_TOKEN_<OWNER>`` is used for that owner's repositories instead, since GitHub ties a
fine-grained token to one owner. ``GITHUB_TOKEN`` and ``gh`` are not tried: they can often write."""
TIMEOUT_S = 15.0
AT_ONCE = 6
PER_PAGE = 100
MAX_PAGES = 10
TITLE_MAX = 300

State = Literal["open", "draft", "merged", "closed", "unknown"]


class Fact(TypedDict):
    repo: str
    number: int
    kind: Literal["pull", "issue", "unknown"]
    state: State
    """``unknown`` when GitHub gave no answer. It never stands for closed."""
    title: str
    url: str
    why: str
    """Why there is no answer, or empty."""


class _NoAnswer(Exception):
    """In a few words of our own, never GitHub's or the caller's."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the token along to wherever it is sent."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_REFUSED = {
    301: "moved",
    403: "refused: a permission or the rate limit",
    404: "not found, or the token may not see it",
    410: "deleted",
    429: "refused: the rate limit",
}


class GitHub:
    def __init__(self, env: Mapping[str, str], base: str = BASE) -> None:
        self._env = env
        self._base = base
        self._opener = urllib.request.build_opener(_NoRedirect())

    def look_up(self, refs: Sequence[tuple[str, int]]) -> list[Fact]:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            return list(pool.map(self._fact, refs))

    def awaiting_review(
        self, repos: Sequence[str], ignore_authors: Sequence[str]
    ) -> tuple[list[Fact], dict[str, str]]:
        """Open pull requests that are not drafts, and why any repository could not be read."""
        ignored = {a.lower() for a in ignore_authors}
        with ThreadPoolExecutor(AT_ONCE) as pool:
            lists = list(pool.map(self._pulls, repos))
        pulls = [
            _pull(repo, row)
            for repo, rows in zip(repos, lists, strict=True)
            if isinstance(rows, list)
            for row in rows
            if not row.get("draft") and _author(row) not in ignored
        ]
        return pulls, {
            r: rows for r, rows in zip(repos, lists, strict=True) if isinstance(rows, str)
        }

    def _fact(self, ref: tuple[str, int]) -> Fact:
        repo, number = ref
        why = "not an answer"
        try:
            if not 0 < number < 2**31:
                raise _NoAnswer("not a number GitHub gives")
            doc = self._get(repo, f"issues/{number}")  # GitHub answers for pull requests here too
        except _NoAnswer as exc:
            doc, why = None, str(exc)
        if not isinstance(doc, dict):
            return Fact(
                repo=repo, number=number, kind="unknown", state="unknown", title="", url="", why=why
            )
        pull = doc.get("pull_request")
        kind: Literal["pull", "issue"] = "issue" if pull is None else "pull"
        return Fact(
            repo=repo,
            number=number,
            kind=kind,
            state=_state(doc, isinstance(pull, dict) and bool(pull.get("merged_at"))),
            title=_title(doc),
            url=_url(repo, number, kind),
            why="",
        )

    def _pulls(self, repo: str) -> list[dict[str, Any]] | str:
        """The rows, or why there are none."""
        rows: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            try:
                doc = self._get(repo, f"pulls?state=open&per_page={PER_PAGE}&page={page}")
            except _NoAnswer as exc:
                return str(exc)
            if not isinstance(doc, list):
                return "not an answer"
            rows += [r for r in doc if isinstance(r, dict) and isinstance(r.get("number"), int)]
            if len(doc) < PER_PAGE:
                break
        return rows

    def _get(self, repo: str, path: str) -> Any:
        if not is_repository(repo):
            raise _NoAnswer("not a repository name (owner/name)")
        variable, token = self._token(repo)
        request = urllib.request.Request(  # noqa: S310 - the base is a constant
            f"{self._base}/repos/{repo}/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ypka",
            },
        )
        try:
            with self._opener.open(request, timeout=TIMEOUT_S) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 401:
                raise _NoAnswer(f"{variable} was refused; it may have expired") from None
            raise _NoAnswer(_REFUSED.get(exc.code, f"status {exc.code}")) from None
        except (OSError, http.client.HTTPException, ValueError):
            raise _NoAnswer("no reply") from None

    def _token(self, repo: str) -> tuple[str, str]:
        """The variable's name too, so that a refusal can say which token it was."""
        owner = re.sub(r"\W", "_", repo.split("/")[0]).upper()
        for variable in (f"{TOKEN_ENV}_{owner}", TOKEN_ENV):
            if token := self._env.get(variable):
                return variable, token
        raise _NoAnswer(f"{TOKEN_ENV} is not set")


def is_repository(name: str) -> bool:
    """``owner/name``, and nothing that could change the address it is put in."""
    return bool(re.fullmatch(r"[A-Za-z0-9-]+/(?!\.{1,2}$)[A-Za-z0-9._-]+", name))


def _state(doc: dict[str, Any], merged: bool) -> State:
    if merged:
        return "merged"
    if doc.get("state") == "closed":
        return "closed"
    if doc.get("state") == "open":
        return "draft" if doc.get("draft") else "open"
    return "unknown"


def _pull(repo: str, row: dict[str, Any]) -> Fact:
    n = row["number"]
    return Fact(
        repo=repo,
        number=n,
        kind="pull",
        state="open",
        title=_title(row),
        url=_url(repo, n, "pull"),
        why="",
    )


def _author(row: dict[str, Any]) -> str:
    return str((row.get("user") or {}).get("login", "")).lower()


def _title(doc: dict[str, Any]) -> str:
    return " ".join(str(doc.get("title") or "").split())[:TITLE_MAX]


def _url(repo: str, number: int, kind: str) -> str:
    return f"https://github.com/{repo}/{'pull' if kind == 'pull' else 'issues'}/{number}"
