"""Standalone CLI for pace: status, why, pause, resume, off, forget (D8, FR-012, FR-016)."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from datetime import datetime, tzinfo
from pathlib import Path

from ypka.pace.config import default_dir
from ypka.pace.store import Busy, PaceStore, forget, locked, status, why


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    tz: tzinfo | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="ypka-pace", description="Pace break-nudge controls")
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="state directory (defaults to owner-only local application support folder)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show current local status and calendar availability")
    sub.add_parser("why", help="one-sentence reason for the last nudge or current hold")
    p_pause = sub.add_parser("pause", help="pause nudges for N minutes (records today for NFR-004)")
    p_pause.add_argument("--minutes", type=int, default=60, help="pause duration in minutes")
    sub.add_parser("resume", help="resume nudges if paused")
    sub.add_parser("off", help="record turning pace off today (NFR-004)")
    sub.add_parser("forget", help="overwrite and delete store and logs, keeping settings")

    args = parser.parse_args(argv)
    directory = args.dir if args.dir is not None else default_dir()
    ref_now = time.time() if now is None else now

    try:
        if args.command == "status":
            print(status(directory, now=ref_now, tz=tz))
            return 0
        if args.command == "why":
            print(why(directory, now=ref_now, tz=tz))
            return 0
        if args.command == "forget":
            removed = forget(directory)
            print("pace store and logs deleted (settings kept)" if removed else "nothing to forget")
            return 0
        with locked(directory), PaceStore(directory) as store:
            state, paused_until, active_nudge_id = store.load_state()
            today = datetime.fromtimestamp(ref_now, tz).strftime("%Y-%m-%d")
            if args.command == "pause":
                if args.minutes < 1:
                    print("pace: --minutes must be at least 1", file=sys.stderr)
                    return 2
                paused_until = ref_now + args.minutes * 60.0
                store.record_pause_day(today, "paused")
                store.save_state(state, paused_until=paused_until, active_nudge_id=active_nudge_id)
                print(f"pace paused for {args.minutes} minutes")
                return 0
            if args.command == "resume":
                store.save_state(state, paused_until=None, active_nudge_id=active_nudge_id)
                print("pace resumed")
                return 0
            if args.command == "off":
                store.record_pause_day(today, "off")
                store.save_state(state, paused_until=None, active_nudge_id=None)
                print("pace turned off")
                return 0
    except Busy as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 2
    return 2
