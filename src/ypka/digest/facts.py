"""What GitHub knows, asked of ypka's GitHub module over MCP (DESIGN 0 and 2.5).

Only numbers and the repository names in ``config.toml`` are sent, never a name off the screen."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from mcp import Client, StdioServerParameters

from ypka.digest.items import Key, Ref

TOKEN_PREFIX = "YPKA_GITHUB_TOKEN"  # noqa: S105 - the variable's name
TIMEOUT_S = 120.0
MOST = 200


@dataclass(slots=True)
class Facts:
    known: dict[Key, Ref] = field(default_factory=dict)
    awaiting: list[Ref] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


class GitHubFacts(Protocol):
    repositories: Sequence[str]

    def facts(self, wanted: Sequence[Key]) -> Facts:
        """Never raises: without GitHub there is still a page, and it says what is missing."""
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
            asyncio.run(self._ask(out, wanted[:MOST], len(wanted) - MOST))
        except Exception as exc:  # another process: anything may come back
            out.problems.append(
                f"GitHub could not be read ({_reason(exc)}). Some of what is merged, or awaits "
                "your review, is only as the screen showed it."
            )
        return out

    async def _ask(self, out: Facts, wanted: Sequence[Key], over: int) -> None:
        """Fills ``out`` as it goes, so a late failure keeps what was already answered."""
        server = StdioServerParameters(
            command=self._command[0], args=list(self._command[1:]), env=self.env
        )
        async with asyncio.timeout(TIMEOUT_S), Client(server) as client:
            if wanted:
                refs = [{"repo": repo, "number": n} for repo, n in wanted]
                rows = (await _call(client, "look_up", {"refs": refs}))["items"]
                found = {(r["repo"], r["number"]): _ref(r) for r in rows if r["state"] != "unknown"}
                out.known = {key: found[key] for key in wanted if key in found}
            asked = {"repos": list(self.repositories), "ignore_authors": self._ignore}
            waiting = await _call(client, "awaiting_review", asked)
        out.awaiting = [_ref(r) for r in waiting["pulls"]]
        if missing := len(wanted) - len(out.known) + max(0, over):
            out.problems.append(
                f"GitHub gave no answer about {missing} pull request(s) or issue(s)."
            )
        if unread := len(waiting["unread"]):
            out.problems.append(
                f"{unread} of {len(self.repositories)} repositories could not be read on GitHub, "
                "so what awaits your review there is missing."
            )


def _reason(exc: BaseException) -> str:
    """The client runs in task groups, which wrap what is raised inside them."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return str(exc) if isinstance(exc, _Failed) else type(exc).__name__


async def _call(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = await client.call_tool(tool, arguments)
    if reply.is_error or reply.structured_content is None:
        raise _Failed(" ".join(getattr(c, "text", "") for c in reply.content)[:200] or "no reply")
    return reply.structured_content


def _ref(row: dict[str, Any]) -> Ref:
    return Ref(row["repo"], row["title"], row["url"], row["state"], row["number"])
