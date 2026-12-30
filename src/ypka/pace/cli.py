"""Standalone CLI for pace: status, why, pause, resume, off, forget (D8, FR-012, FR-016)."""

from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from collections.abc import Callable, Sequence
from datetime import datetime, tzinfo
from pathlib import Path

from ypka.pace.config import default_dir
from ypka.pace.loop import run
from ypka.pace.nudge import Nudger, pick
from ypka.pace.store import (
    Busy,
    PaceStore,
    StoreUnreadable,
    forget_all,
    locked,
    remove_busy_files,
    status,
    why,
)
from ypka.pace.types import State

MAX_PAUSE_MINUTES = 7 * 24 * 60


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    tz: tzinfo | None = None,
    nudger: Callable[[], Nudger] = pick,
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

    sub.add_parser("run", help="look once a minute until stopped")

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
        if args.command == "run":
            run(directory, nudger=nudger)
            return 0
        if args.command == "forget":
            removed, on_screen = forget_all(directory)
            _recall(on_screen, nudger)
            print("pace store and logs deleted (settings kept)" if removed else "nothing to forget")
            return 0
        on_screen, message = _control(args, directory, now=ref_now, tz=tz)
        _recall(on_screen, nudger)  # after the lock was let go: it takes seconds
        print(message)
        return 0
    except KeyboardInterrupt:
        return 0
    except (Busy, StoreUnreadable) as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"pace: {exc}", file=sys.stderr)
        return 2


def _control(
    args: argparse.Namespace, directory: Path, *, now: float, tz: tzinfo | None
) -> tuple[str | None, str]:
    """``pause``, ``resume`` or ``off``: the nudge to recall, and what to tell the person."""
    with locked(directory), PaceStore(directory) as store:
        stored = store.load_state()
        if args.command == "resume":
            store.save_state(
                stored.state,
                paused_until=None,
                active_nudge_id=stored.active_nudge_id,
                off=False,
            )
            store.log_event("resumed", now=now, tz=tz)
            return None, "pace resumed"

        if stored.off:
            if args.command == "off":
                remove_busy_files(directory)
            return None, "pace is already off; `resume` turns it on again"

        today = datetime.fromtimestamp(now, tz).strftime("%Y-%m-%d")
        asked_before = store.annoyance_triggered(today)
        off = args.command == "off"
        store.record_pause_day(today, "off" if off else "paused")
        store.log_event("turned_off" if off else "paused", now=now, tz=tz)
        message = "pace turned off" if off else f"pace paused for {args.minutes} minutes"
        if store.annoyance_triggered(today) and not asked_before:  # NFR-004: stop and ask
            store.log_event("annoyance_stop", now=now, tz=tz)
            message = (
                "You paused pace or turned it off on 3 of the last 7 days, so it is off now."
                " Is it more bother than help? `resume` turns it on again."
            )
            off = True
        if off:
            # Nothing is read from here on, so what came after a recent nudge stays unknown.
            store.mark_unknown_gap(now, now)
        store.save_state(
            _only_the_day(stored.state) if off else _without_the_stretch(stored.state),
            paused_until=None if off else now + args.minutes * 60.0,
            active_nudge_id=None,
            off=off,
        )
        if off:
            remove_busy_files(directory)
        return stored.active_nudge_id, message


def _without_the_stretch(state: State) -> State:
    """Active time starts from zero after a pause (FR-006), and a break is still noticed."""
    return dataclasses.replace(
        state,
        active_seconds=0.0,
        first_fired=False,
        firm_fired=False,
        first_delayed=False,
        firm_delayed=False,
        nudge_on_screen=False,
    )


def _only_the_day(state: State) -> State:
    """Nothing is known about the time while pace is off, but the day's limits still count."""
    return State(
        day=state.day,
        first_decisions_today=state.first_decisions_today,
        firm_nudges_today=state.firm_nudges_today,
        breaks_today=state.breaks_today,
        pair_next=state.pair_next,
    )


def _recall(nudge_id: str | None, nudger: Callable[[], Nudger]) -> None:
    if nudge_id is not None:
        nudger().recall(nudge_id)
