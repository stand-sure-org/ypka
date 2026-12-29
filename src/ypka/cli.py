"""``ypka digest``: collect, then write the page. Each half can be run alone. The commands print
counts and the page's path, never captured text."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import shlex
import signal
import sys
import time
import webbrowser
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from datetime import time as clock
from functools import partial
from pathlib import Path

from nats.errors import Error as NatsError

from ypka.digest import config, daily, run, seesaw
from ypka.digest.facts import GitHubModule
from ypka.digest.group import group
from ypka.digest.model import ModelDown, Ollama
from ypka.digest.store import Busy, Store, default_dir, locked


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ypka")
    digest = parser.add_subparsers(dest="module", required=True).add_parser(
        "digest", help="collect, then write the page"
    )
    commands = digest.add_subparsers(dest="command")
    commands.add_parser("collect", help="save the memos SeeSaw has waiting for ypka")
    commands.add_parser("page", help="write a page from what is saved")
    commands.add_parser("status", help="what is saved for the next page")
    commands.add_parser("review", help="mark the pages' items in the browser, until ctrl-c")
    commands.add_parser("serve", help="let a local agent read the pages, over MCP on stdin")
    each = commands.add_parser("daily", help="for launchd, every hour: collect, and one page a day")
    each.add_argument("--at", type=clock.fromisoformat, default=clock(7), help="default: 07:00")
    each.add_argument(
        "--through", type=shlex.split, default=[], help='what sets the secrets, "fnox exec --"'
    )
    args = parser.parse_args(argv)
    directory = default_dir()
    if args.command == "status":
        return _status(directory)
    if args.command == "serve":
        return _serve(directory)
    if args.command == "review":
        return _review(directory)
    if args.command == "daily":
        return _daily(directory, args.through, args.at)
    try:
        with locked(directory):
            return _run(directory, collect=args.command != "page", page=args.command != "collect")
    except Busy as exc:
        return _fail(str(exc), daily.BUSY)
    except ValueError as exc:
        return _fail(str(exc), 2)
    except (ModelDown, run.NothingRead) as exc:
        return _fail(f"{exc}. Nothing was deleted; run ypka digest page to try again", 1)


def _fail(message: str, code: int) -> int:
    print(f"ypka: {message}", file=sys.stderr)
    return code


def _daily(directory: Path, through: Sequence[str], at: clock) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the half that runs ends too
    now = datetime.now().astimezone()
    print(f"{now:%Y-%m-%d %H:%M}", flush=True)
    digest = [*through, daily.own_command(), "digest"]
    tell = partial(daily.tell_owner, directory)
    return daily.tick(directory, digest, now=now, at=at, run=daily.run_child, tell=tell)


def _run(directory: Path, *, collect: bool, page: bool) -> int:
    models = None
    if page:  # a wrong setting is found before anything is done
        settings = config.load(directory)
        models = [Ollama(settings.ollama, name) for name in (settings.writer, settings.checker)]
    code = 0
    if collect:
        password = os.environ.get(seesaw.PASSWORD_ENV)
        if not password:
            return _fail(f"{seesaw.PASSWORD_ENV} is not set (run through fnox exec)", 2)
        url = os.environ.get("SEESAW_NATS_URL", seesaw.DEFAULT_URL)
        seesaw.check_url(url)
        try:
            outcomes, expired = asyncio.run(_collect(directory, url, password))
        except (NatsError, OSError) as exc:  # the type only: a message can hold the address
            return _fail(f"cannot read SeeSaw's memos ({type(exc).__name__})", 1)
        print(", ".join(f"{n} {what}" for what, n in sorted(outcomes.items())) or "nothing new")
        problems: list[str] = []
        if expired:
            late = f"{expired} event(s) over 48 hours old were deleted, never used in a page."
            print(late)
            problems.append(late)
        if outcomes["lost"]:
            problems.append(f"{outcomes['lost']} memo(s) could not be saved.")
        _report(directory, problems)
        code = 1 if outcomes["lost"] or outcomes["settle_error"] else 0
    if models is None:
        return code
    for model in models:  # after collecting: SeeSaw's copy expires whether a model is up or not
        model.verify()
    print("writing the page; this takes some minutes", flush=True)
    github = None
    if settings.repositories:
        github = GitHubModule(settings.repositories, settings.ignore_authors, os.environ)
    store = Store(directory)
    try:
        result = run.make(
            store,
            directory,
            settings.projects,
            *models,
            now=datetime.now().astimezone(),
            problems=store.problems(),
            github=github,
        )
        if result is not None:
            store.forget_problems()
    finally:
        store.close()
    if result is None:
        print("nothing saved, so no page")
        return code
    print(", ".join(f"{n} {kind}" for kind, n in result.kinds.items()) or "no items")
    print(f"{result.used} events used, {result.held} kept for the next page")
    print(result.path)
    return code


def _report(directory: Path, problems: Sequence[str]) -> None:
    """Kept for the next page, which may be another run's."""
    if not problems:
        return
    store = Store(directory)
    try:
        for problem in problems:
            store.report(problem)
    finally:
        store.close()


async def _collect(directory: Path, url: str, password: str) -> tuple[Counter[str], int]:
    store = Store(directory)
    try:
        expired = store.expire(time.time_ns() // 1_000_000)
        async with seesaw.memos(url, password) as (sub, kv):
            return await seesaw.drain(sub, kv, store.save), expired
    finally:
        store.close()


def _serve(directory: Path) -> int:
    """Only when the owner has said so. stdout belongs to the protocol."""
    try:
        allowed = config.load(directory).agents == "local"
    except ValueError as exc:
        return _fail(str(exc), 2)
    if not allowed:
        need = 'agents = "local"'
        return _fail(f"no agent may read the pages unless config.toml says {need}", 2)
    from ypka.digest.serve import build

    build(directory).run("stdio")
    return 0


def _review(directory: Path) -> int:
    """Without the lock: a page can be written meanwhile."""
    from ypka.digest.review import Review

    with Review(directory) as server:
        print(f"review at {server.origin}, until ctrl-c", flush=True)
        if not webbrowser.open(server.link):
            print(f"open this link; it works once: {server.link}", flush=True)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    return 0


def _status(directory: Path) -> int:
    if not (directory / "events.db").exists():
        print("nothing saved")
        return 0
    store = Store(directory)
    try:
        events = store.events()
    finally:
        store.close()
    groups = group(events)
    minutes = sum(g.minutes for g in groups)
    hours = len({g.hour for g in groups})
    print(
        f"{len(events)} events, {len(groups)} groups, {hours} hours, {minutes:.0f} active minutes"
    )
    return 0
