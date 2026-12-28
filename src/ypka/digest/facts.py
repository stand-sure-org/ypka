"""What GitHub knows, asked of ypka's GitHub module over MCP (DESIGN 0 and 2.5).

Only numbers and the repository names in ``config.toml`` are sent, never a name off the screen."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp import Client, StdioServerParameters

from ypka.digest.attention import Alert, Attention, missing
from ypka.digest.items import Key, Ref
from ypka.github.pull import Pull

TOKEN_PREFIX = "YPKA_GITHUB_TOKEN"  # noqa: S105 - the variable's name
TIMEOUT_S = 120.0
MOST = 200
MOST_PULLS = 40


@dataclass(slots=True)
class Facts:
    known: dict[Key, Ref] = field(default_factory=dict)
    awaiting: list[Ref] = field(default_factory=list)
    attention: Attention | None = None
    """None: not known."""
    problems: list[str] = field(default_factory=list)


class GitHubFacts(Protocol):
    repositories: Sequence[str]

    def facts(self, wanted: Sequence[Key]) -> Facts:
        """Never raises: without GitHub there is still a page, and it says what is missing."""
        ...

    def pulls(self, wanted: Sequence[Key]) -> tuple[dict[Key, Pull], list[str]]:
        """Each with its changes, and in words what could not be read. Never raises either."""
        ...


class _Failed(Exception):
    """In words that may go on the page."""


class GitHubModule:
    def __init__(
        self,
        repositories: Sequence[str],
        ignore_authors: Sequence[str],
        env: Mapping[str, str],
        command: Sequence[str] = (sys.executable, "-m", "ypka.github"),
    ) -> None:
        self.repositories = repositories
        self._ignore = list(ignore_authors)
        self.env = {k: v for k, v in env.items() if k.startswith(TOKEN_PREFIX)}
        self._command = command

    def facts(self, wanted: Sequence[Key]) -> Facts:
        out = Facts()
        try:
            asyncio.run(self._ask(out, wanted))
        except Exception as exc:  # another process: anything may come back
            out.problems.append(_unread(exc))
            if out.attention is None:
                out.problems.append(_no_attention(exc))
        return out

    def pulls(self, wanted: Sequence[Key]) -> tuple[dict[Key, Pull], list[str]]:
        read: dict[Key, Pull] = {}
        whys: dict[Key, str] = {}
        if wanted:
            try:
                asyncio.run(self._pulls(read, whys, wanted[:MOST_PULLS]))
            except Exception as exc:  # another process: anything may come back
                whys |= {key: _reason(exc) for key in wanted[:MOST_PULLS] if key not in read}
        if len(wanted) > MOST_PULLS:
            whys |= dict.fromkeys(wanted[MOST_PULLS:], f"only the first {MOST_PULLS} are read")
        if not whys:
            return read, []
        why = _reasons(list(whys.values()))
        return read, [f"{len(whys)} waiting pull request(s) have no brief{why}."]

    async def _pulls(
        self, read: dict[Key, Pull], whys: dict[Key, str], wanted: Sequence[Key]
    ) -> None:
        """Fills both as it goes."""
        async with asyncio.timeout(3 * TIMEOUT_S), Client(self._server()) as client:
            for repo, number in wanted:
                try:
                    async with asyncio.timeout(TIMEOUT_S):
                        reply = await _call(client, "read_pull", {"repo": repo, "number": number})
                except (_Failed, TimeoutError) as exc:
                    whys[repo, number] = _reason(exc)
                    continue
                if reply["pull"]:
                    read[repo, number] = reply["pull"]
                else:
                    whys[repo, number] = reply["why"]

    def _server(self) -> StdioServerParameters:
        return StdioServerParameters(
            command=self._command[0], args=list(self._command[1:]), env=self.env
        )

    async def _ask(self, out: Facts, wanted: Sequence[Key]) -> None:
        """Fills ``out`` as it goes. The questions stand apart: one may fail alone, and
        the longest comes last."""
        async with asyncio.timeout(3 * TIMEOUT_S), Client(self._server()) as client:
            for ask, told in (
                (lambda: self._known(client, wanted, out), _unread),
                (lambda: self._awaiting(client, out), _unread),
                (lambda: self._attention(client, out), _no_attention),
            ):
                try:
                    async with asyncio.timeout(TIMEOUT_S):
                        await ask()
                except Exception as exc:
                    if (problem := told(exc)) not in out.problems:
                        out.problems.append(problem)

    async def _known(self, client: Client, wanted: Sequence[Key], out: Facts) -> None:
        if not wanted:
            return
        refs = [{"repo": repo, "number": n} for repo, n in wanted[:MOST]]
        rows = (await _call(client, "look_up", {"refs": refs}))["items"]
        found = {(r["repo"], r["number"]): _ref(r) for r in rows if r["state"] != "unknown"}
        out.known = {key: found[key] for key in wanted if key in found}
        if missing := len(wanted) - len(out.known):
            why = _reasons([r["why"] for r in rows if r["state"] == "unknown"])
            out.problems.append(
                f"GitHub gave no answer about {missing} pull request(s) or issue(s){why}."
            )

    async def _awaiting(self, client: Client, out: Facts) -> None:
        asked = {"repos": list(self.repositories), "ignore_authors": self._ignore}
        reply = await _call(client, "awaiting_review", asked)
        out.awaiting = [_ref(r) for r in reply["pulls"]]
        if unread := reply["unread"]:
            out.problems.append(
                f"{len(unread)} of {len(self.repositories)} repositories could not be read on "
                f"GitHub{_reasons(list(unread.values()))}, so what awaits your review there is "
                "missing."
            )

    async def _attention(self, client: Client, out: Facts) -> None:
        reply = await _call(client, "needs_attention", {"repos": list(self.repositories)})
        unread = [(u["repo"], u["what"]) for u in reply["unread"]]
        out.attention = Attention(
            alerts=[Alert(**a) for a in reply["alerts"]],
            unread=set(unread),
            off=[(o["repo"], o["what"]) for o in reply["off"]],
        )
        if unread:
            out.problems.append(missing(unread, _reasons([u["why"] for u in reply["unread"]])))


def _no_attention(exc: BaseException) -> str:
    return f"What needs attention on GitHub is not known ({_reason(exc)})."


def _unread(exc: BaseException) -> str:
    return (
        f"GitHub could not be read ({_reason(exc)}). Some of what is merged, or awaits your "
        "review, is only as the screen showed it."
    )


def _reasons(whys: Sequence[str]) -> str:
    known = "; ".join(sorted({w for w in whys if w}))
    return f" ({known})" if known else ""


def _reason(exc: BaseException) -> str:
    """The client runs in task groups, which wrap what is raised inside them."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return str(exc) if isinstance(exc, _Failed) else type(exc).__name__


async def _call(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = await client.call_tool(tool, arguments)
    if reply.is_error or reply.structured_content is None:
        said = " ".join(getattr(c, "text", "") for c in reply.content)
        raise _Failed(said.removeprefix(f"Error executing tool {tool}: ")[:200] or "no reply")
    return reply.structured_content


def _ref(row: dict[str, Any]) -> Ref:
    return Ref(row["repo"], row["title"], row["url"], row["state"], row["number"])
