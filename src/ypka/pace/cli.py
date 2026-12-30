"""Standalone CLI for pace: status, why, pause, resume, off, forget (D8, FR-012, FR-016)."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from datetime import datetime, tzinfo
from pathlib import Path

from ypka.pace.config import default_dir
from ypka.pace.store import Busy, PaceStore, StoreUnreadable, forget, locked, status, why

MAX_PAUSE_MINUTES = 7 * 24 * 60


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
    sub.add_parser("resume", help="resume nudges if paused or turned off")
    sub.add_parser("off", help="turn pace off until resumed (records today for NFR-004)")
    sub.add_parser("forget", help="delete store and logs, keeping settings")

    args = parser.parse_args(argv)
    if args.command == "pause" and not 1 <= args.minutes <= MAX_PAUSE_MINUTES:
        print(
            f"pace: --minutes must be 1 to {MAX_PAUSE_MINUTES} (one week); use `off` for longer",
            file=sys.stderr,
        )
        return 2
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
            stored = store.load_state()
            today = datetime.fromtimestamp(ref_now, tz).strftime("%Y-%m-%d")
            if args.command == "pause":
                paused_until = ref_now + args.minutes * 60.0
                store.record_pause_day(today, "paused")
                store.save_state(
                    stored.state,
                    paused_until=paused_until,
                    active_nudge_id=stored.active_nudge_id,
                    off=stored.off,
                )
                print(f"pace paused for {args.minutes} minutes")
                return 0
            if args.command == "resume":
                store.save_state(
                    stored.state,
                    paused_until=None,
                    active_nudge_id=stored.active_nudge_id,
                    off=False,
                )
                print("pace resumed")
                return 0
            if args.command == "off":
                store.record_pause_day(today, "off")
                store.save_state(
                    stored.state,
                    paused_until=None,
                    active_nudge_id=None,
                    off=True,
                )
                print("pace turned off")
                return 0
    except (Busy, StoreUnreadable) as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 2
    return 2
