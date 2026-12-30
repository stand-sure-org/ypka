#!/usr/bin/env python3
"""Checks that run before a push, for the rules that must not be broken (pace PLAN, C1).

    python3 scripts/push_checks.py install        once per clone; its worktrees share it
    python3 scripts/push_checks.py range A..B     what CI runs

Every commit that is new to the remote is read, not only the last: a file added in one commit
and deleted in the next would still be public. A refusal names the commit, file, line and rule,
and never the text that matched, because that may be the private part.

These are tripwires for mistakes, not a wall against someone who means to get past them. In
particular, no program can recognise every personal figure in prose: the reviewer still looks.
Commit messages aren't read, and pace's schema is looked for only in .py and .sql files.
Standard library only, and no newer than Python 3.9, since a hook runs whatever python3 it finds.
"""

from __future__ import annotations

import ast
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Iterator, NamedTuple  # noqa: UP035

AGENT_VARIABLES = (
    "CLAUDECODE",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "GEMINI_CLI",
    "CODEX_THREAD_ID",
)
PACE_CODE = "src/ypka/pace/"
PACE_FILES = (PACE_CODE, "tests/pace/", ".specify/features/pace/")
PACE_REVIEWS = ".specify/features/pace/reviews/"


class Problem(NamedTuple):
    rule: str
    path: str = ""
    line: int = 0


# --- commits --------------------------------------------------------------------------------


def check_commit(raw: bytes, *, agent: bool) -> list[Problem]:
    """``raw`` is the commit object. A signature is the owner's, so an agent's commit has none.
    Commits that GitHub made carry GitHub's own signature."""
    header = raw.split(b"\n\n", 1)[0].decode("utf-8", "replace")
    if not re.search(r"^gpgsig(-sha256)? ", header, re.M):
        return []
    people = re.findall(r"^(?:author|committer) .*<(.*)>", header, re.M)
    if people and people[-1] == "noreply@github.com":
        return []
    by_bot = any("[bot]@" in email for email in people)
    return [Problem("signed-agent-commit")] if agent or by_bot else []


# --- files ----------------------------------------------------------------------------------

FORBIDDEN_NAME = re.compile(
    r"\.(db|sqlite3?)(-(wal|shm|journal))?$|\.(log|key|pem|p12|py[co])$|^\.env(\..+)?$"
    r"|^\.last-thought-timestamp$",
    re.I,
)
HOME_PATH = re.compile(
    r"(?<![\w.])/(?:Users|home)/[\w.-]+|(?<![\w.])/(?:Volumes/Repos|private/tmp)\b"
)
EMAIL = re.compile(r"[\w.+\[\]-]+@((?:[\w-]+\.)+[A-Za-z]{2,})")
SAFE_DOMAIN = re.compile(
    r"(^|\.)(example\.(com|org|net)|example|invalid|test|localhost|users\.noreply\.github\.com)$",
    re.I,
)
SAFE_ADDRESSES = ("noreply@anthropic.com", "noreply@github.com", "git@github.com")
FIGURE = re.compile(
    r"\b\d+(?:\.\d+)?\s+(?:active\s+)?(?:hours?|breaks?|nudges?|pauses?|decisions?|meetings?|meals?)\b"
    r"|\b\d{1,2}:\d{2}\b",
    re.I,
)
FIGURE_TABLE = re.compile(
    r"^\s*\|.*\b(hours?|breaks?|nudges?|pauses?|decisions?|meetings?|meals?)\b.*\|", re.I
)


def check_file(path: str, data: bytes) -> list[Problem]:
    out = []
    name = PurePosixPath(path).name
    if path.startswith(".claude/ledger/") or (
        FORBIDDEN_NAME.search(name) and name != ".env.example"
    ):
        out.append(Problem("private-file", path))
    elif data.startswith(b"SQLite format 3\0"):
        out.append(Problem("database-content", path))
    if not path.startswith(PACE_FILES) or b"\0" in data:
        return out
    text = data.decode("utf-8", "replace")
    for number, line in enumerate(text.splitlines(), 1):
        if HOME_PATH.search(line):
            out.append(Problem("home-path", path, number))
        if any(
            m.group(0) not in SAFE_ADDRESSES and not SAFE_DOMAIN.search(m.group(1))
            for m in EMAIL.finditer(line)
        ):
            out.append(Problem("mail-address", path, number))
    # delphi-*.md are reviews of a design, before anyone has used it.
    if path.startswith(PACE_REVIEWS) and not name.startswith("delphi-"):
        out += [
            Problem("personal-figure", path, number)
            for number, line in enumerate(text.splitlines(), 1)
            if FIGURE.search(line) or FIGURE_TABLE.search(line)
        ]
    if path.startswith(PACE_CODE):
        if path.endswith(".sql"):
            out += check_schema(path, text, 1)
        elif path.endswith(".py"):
            out += check_python(path, text)
    return out


# --- pace's code ----------------------------------------------------------------------------

FORBIDDEN_MODULES = frozenset(
    "socket socketserver ssl urllib http httpx requests aiohttp nats ftplib smtplib poplib imaplib"
    " telnetlib xmlrpc websockets mcp asyncssh paramiko"
    " ApplicationServices HIServices Accessibility AppKit Cocoa ScreenCaptureKit".split()
)
FORBIDDEN_NAMES = re.compile(
    r"^(AXUIElement|AXIsProcess|CGEventTap|CGWindowList|NSWorkspace|SCShareable)"
)
NETWORK_TOOLS = frozenset("curl wget nc ncat ssh scp sftp telnet dig nslookup host".split())
OTHER_YPKA = re.compile(r"^ypka(\.(?!pace(\.|$)|learn(\.|$))|$)")
CALENDAR_DETAILS = frozenset(
    "title summary location place attendees guests notes description"
    " calendar calendar_name extra".split()
)
CALENDAR_CLASS = re.compile(r"busy|calendar|meeting|span|event", re.I)


def _bad_module(module: str) -> bool:
    return module.split(".")[0] in FORBIDDEN_MODULES or bool(OTHER_YPKA.match(module))


def _imported(node: ast.AST, path: str) -> Iterator[str]:
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
    elif isinstance(node, ast.ImportFrom):
        base = node.module or ""
        package = PurePosixPath(path).parts[1:-1]  # without src/ and the file
        if node.level:
            base = ".".join(
                [*package[: max(0, len(package) - node.level + 1)], *filter(None, [base])]
            )
        if node.level > len(package):
            yield "ypka"  # leaves pace, wherever it leads
        elif base == "ypka":
            yield from (f"ypka.{alias.name}" for alias in node.names)
        else:
            yield base


def _constant(node: ast.AST | None) -> str | None:
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        node = node.elts[0]
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _bad_call(node: ast.Call) -> str | None:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    args = node.args or [k.value for k in node.keywords if k.arg == "args"]
    first = _constant(args[0]) if args else None
    if name in ("__import__", "import_module"):
        return "import" if first is None or _bad_module(first) else None
    is_list = bool(args) and isinstance(args[0], (ast.List, ast.Tuple))
    runs = is_list or name in (
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "system",
        "popen",
    )
    words = first.split() if first and runs else []
    return "network-tool" if words and PurePosixPath(words[0]).name in NETWORK_TOOLS else None


def check_python(path: str, text: str) -> list[Problem]:
    """Reads the syntax tree, so a comment or docstring that names a module is fine."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [Problem("unreadable-python", path)]
    out = []
    prose = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if any(_bad_module(module) for module in _imported(node, path)):
            out.append(Problem("import", path, line))
        names = [a.name for a in node.names] if isinstance(node, ast.ImportFrom) else []
        if isinstance(node, (ast.Attribute, ast.Name)):
            names = [node.attr if isinstance(node, ast.Attribute) else node.id]
        if any(FORBIDDEN_NAMES.match(name) for name in names):
            out.append(Problem("import", path, line))
        if isinstance(node, ast.Call):
            rule = _bad_call(node)
            if rule:
                out.append(Problem(rule, path, line))
        if isinstance(node, ast.ClassDef) and CALENDAR_CLASS.search(node.name):
            fields = {
                n.target.id
                for n in node.body
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
            }
            if len(fields) > 2 or fields & CALENDAR_DETAILS:
                out.append(Problem("calendar-type", path, line))
        if isinstance(node, ast.JoinedStr) and DDL.search(
            "".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)
        ):
            out.append(Problem("store-schema", path, line))  # built at run time: not checkable
        elif (
            isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose
        ):
            out += check_schema(path, node.value, line)
    return out


# --- the store ------------------------------------------------------------------------------

DDL = re.compile(
    r"\b(CREATE\s+(TEMP\w*\s+|VIRTUAL\s+)?TABLE|ALTER\s+TABLE)\s+[\w\"'`\[]+\s*(\(|\w)", re.I
)
TABLES = {
    # SPEC 0.3 FR-015: decisions, paused_days, and one overwritten current_state row.
    "decisions": {
        "time",
        "rule",
        "status",
        "delayed",
        "active_step",
        "breaks_today",
        "next_break",
        "next_break_unknown",
    },
    "paused_days": {"day", "kind"},
    "current_state": {
        "id",
        "day",
        "last_tick",
        "last_input_at",
        "active_seconds",
        "away_seconds",
        "away_start",
        "in_break",
        "break_started_at",
        "first_fired",
        "firm_fired",
        "first_delayed",
        "firm_delayed",
        "nudge_on_screen",
        "first_decisions_today",
        "firm_nudges_today",
        "breaks_today",
        "pair_next",
        "calendar_available",
        "last_hold_reason",
        "paused_until",
        "active_nudge_id",
        "off",
    },
    "h1_result": {
        "id",
        "scored_at",
        "outcome",
        "lift_points",
        "ci_low_points",
        "ci_high_points",
        "stopped_by_nfr004",
    },
}
"""SPEC 0.7 FR-015. A change here is a change to what pace keeps, so it needs the SPEC to change."""


def _only_tables(action: int, arg: str | None, *_: object) -> int:
    """What a script may do while SQLite reads it: make tables and indexes, nothing else."""
    if action in (
        sqlite3.SQLITE_CREATE_TABLE,
        sqlite3.SQLITE_CREATE_INDEX,
        sqlite3.SQLITE_REINDEX,
        sqlite3.SQLITE_READ,
    ):
        return sqlite3.SQLITE_OK
    writes = action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE)
    if writes and arg in ("sqlite_master", "sqlite_schema"):  # SQLite's own list of tables
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def check_schema(path: str, sql: str, line: int) -> list[Problem]:
    """Lets SQLite read the schema, in memory, and looks at what it made."""
    if not DDL.search(sql):
        return []
    bad = [Problem("store-schema", path, line)]
    if re.search(r"\bALTER\s+TABLE\b", sql, re.I):
        return bad
    db = sqlite3.connect(":memory:")
    try:
        db.set_authorizer(_only_tables)
        db.set_progress_handler(lambda: 1, 100_000)  # more steps than any schema needs: stop
        db.executescript(sql)
        db.set_authorizer(lambda *_: sqlite3.SQLITE_OK)  # None works only from Python 3.11
        made = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view')"
            " UNION ALL SELECT name, sql FROM sqlite_temp_master"
        ).fetchall()
        for name, source in made:
            info = db.execute("SELECT * FROM pragma_table_info(?)", (name,)).fetchall()
            if not {row[1] for row in info} <= TABLES.get(name, set()):
                return bad
            keys = [row[1] for row in info if row[5]]
            one_row = keys == ["id"] and re.search(r"CHECK\s*\(\s*id\s*=\s*1\s*\)", source, re.I)
            if name in ("current_state", "h1_result") and not one_row:
                return bad
    except sqlite3.Error:
        return bad
    finally:
        db.close()
    return []


# --- git ------------------------------------------------------------------------------------


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def check_commits(revisions: list[str], *, agent: bool) -> list[tuple[str, Problem]]:
    out = []
    for commit in git("rev-list", "--reverse", *revisions).decode().split():
        found = check_commit(git("cat-file", "commit", commit), agent=agent)
        # -c: for a merge, only files that differ from every parent.
        entries = git(
            "diff-tree", "--root", "-r", "-c", "--no-commit-id", "--name-only", "-z", commit
        )
        for name in filter(None, entries.split(b"\0")):
            path = os.fsdecode(name)
            entry = git("--literal-pathspecs", "ls-tree", "-z", "--full-tree", commit, "--", path)
            kind_and_id = entry.split(b"\t", 1)[0].split()
            if len(kind_and_id) == 3 and kind_and_id[1] == b"blob":  # else deleted, or a submodule
                blob = git("cat-file", "blob", kind_and_id[2].decode())
                found += check_file(path, blob)
        out += [(commit[:9], problem) for problem in found]
    return out


def known_refs(remote: str) -> list[str]:
    """What ``remote`` (a name, or a URL) already has, as far as this clone knows. Another
    remote's commits don't count: what is on a backup may not be public."""

    def place(url: str) -> str:
        """``host/owner/repo``, the same for https and ssh."""
        url = re.sub(r"^([a-z+]+://)?([^/@]+@)?|(\.git)?/*$", "", url)
        return url.replace(":", "/")

    names = git("remote").decode().split()
    if remote not in names:
        names = [
            n for n in names if place(git("remote", "get-url", n).decode().strip()) == place(remote)
        ]
        return [f"--remotes={n}" for n in names]
    return [f"--remotes={remote}"]


def pushed_revisions(remote_name: str, lines: list[str]) -> list[list[str]]:
    """git's pre-push input: ``<local ref> <local id> <remote ref> <remote id>`` a line."""
    out = []
    for line in lines:
        _, local, _, remote = line.split()
        if not local.strip("0"):
            continue  # a branch is being deleted
        known = (
            remote.strip("0")
            and not subprocess.run(
                ["git", "cat-file", "-e", remote],
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
        )
        out.append([local, "--not", *known_refs(remote_name), *([remote] if known else [])])
    return out


# --- the hook -------------------------------------------------------------------------------

MARK = "# ypka push checks"
HOOK = f"""#!/bin/sh
{MARK}: installed by scripts/push_checks.py
script="$(git rev-parse --show-toplevel)/scripts/push_checks.py"
if [ -f "$script" ]; then exec python3 "$script" pre-push "$@"; fi
# A branch from before the checks: use main's.
copy="$(mktemp)" && trap 'rm -f "$copy"' EXIT
git show origin/main:scripts/push_checks.py > "$copy" && python3 "$copy" pre-push "$@"
"""


def hook_path() -> Path:
    return Path(
        os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-common-dir")).strip(),
        "hooks",
        "pre-push",
    )


def installed() -> bool:
    path = hook_path()
    return path.is_file() and MARK in path.read_text(errors="replace") and os.access(path, os.X_OK)


def install() -> int:
    path = hook_path()
    if path.exists() and not installed():
        print(f"{path} exists and is not ours: add the checks to it by hand", file=sys.stderr)
        return 1
    path.parent.mkdir(exist_ok=True)
    path.write_text(HOOK)
    path.chmod(0o755)
    print("push checks installed")
    return 0


def main(argv: list[str]) -> int:
    agent = any(os.environ.get(name) for name in AGENT_VARIABLES)
    if argv == ["install"]:
        return install()
    if argv[:1] == ["pre-push"] and len(argv) > 1:
        ranges = pushed_revisions(argv[1], sys.stdin.read().splitlines())
    elif len(argv) == 2 and argv[0] == "range":
        ranges = [[argv[1]]]
    else:
        print(__doc__, file=sys.stderr)
        return 2
    found = dict.fromkeys(hit for r in ranges for hit in check_commits(r, agent=agent))
    for commit, (rule, path, line) in found:
        print(f"push refused: {commit} {rule} {path}{f':{line}' if line else ''}", file=sys.stderr)
    if found:
        print(
            "Nothing was pushed. Fix the commit itself: a later commit that removes the text would"
            " still publish it.",
            file=sys.stderr,
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
