"""``ypka digest collect`` and ``ypka digest status``. They print counts, never captured text."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from nats.errors import Error as NatsError

from ypka.digest import seesaw
from ypka.digest.group import group
from ypka.digest.store import Busy, Store, default_dir, locked


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ypka")
    digest = parser.add_subparsers(dest="module", required=True).add_parser("digest")
    commands = digest.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="save the memos SeeSaw has waiting for ypka")
    commands.add_parser("status", help="what is saved for the next digest")
    args = parser.parse_args(argv)
    directory = default_dir()
    if args.command == "status":
        return _status(directory)
    password = os.environ.get(seesaw.PASSWORD_ENV)
    if not password:
        print(f"{seesaw.PASSWORD_ENV} is not set (run through fnox exec)", file=sys.stderr)
        return 2
    url = os.environ.get("SEESAW_NATS_URL", seesaw.DEFAULT_URL)
    try:
        with locked(directory):
            outcomes, expired = asyncio.run(_collect(directory, url, password))
    except (Busy, ValueError) as exc:
        print(f"ypka: {exc}", file=sys.stderr)
        return 2
    except (NatsError, OSError) as exc:  # the type only: a message can hold the address
        print(f"ypka: cannot read SeeSaw's memos ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(", ".join(f"{n} {what}" for what, n in sorted(outcomes.items())) or "nothing new")
    if expired:
        print(f"{expired} events over 48 hours old deleted, never used in a digest")
    return 1 if outcomes["lost"] or outcomes["settle_error"] else 0


async def _collect(directory: Path, url: str, password: str) -> tuple[Counter[str], int]:
    store = Store(directory)
    try:
        expired = store.expire(time.time_ns() // 1_000_000)
        async with seesaw.memos(url, password) as (sub, kv):
            return await seesaw.drain(sub, kv, store.save), expired
    finally:
        store.close()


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
