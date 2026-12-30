"""Once a minute: read, decide, show, store (FR-020).

The store's lock is let go while a nudge is shown or recalled, since that takes seconds. So the
nudge's id is stored first, as ``failed``, and becomes ``sent`` once it was handed over. Whoever
takes the id out of the store recalls that nudge: a pause, ``off`` or ``forget`` in between wins,
and a crash in between can't nudge twice.
"""

from __future__ import annotations

import dataclasses
import fcntl
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Protocol

from ypka.pace.calendar_busy import read_busy_json
from ypka.pace.config import (
    H1_HORIZON_SECONDS,
    PaceConfig,
    ensure_pace_dir,
    load_config,
    save_config,
)
from ypka.pace.nudge import Nudger, new_id, pick
from ypka.pace.rules import Coin, PaceRules
from ypka.pace.signals import SignalUnavailable, SleepMeter, idle_seconds, is_locked
from ypka.pace.store import DB_NAME, Busy, LogEvent, PaceStore, StoreUnreadable, locked
from ypka.pace.types import BusySpan, Decision, Sample

RUN_LOCK = "run.lock"
MINUTE = 60.0


class Signals(Protocol):
    """Asked while the store is locked, so each answer has to be quick."""

    def idle_seconds(self) -> float: ...
    def is_locked(self) -> bool: ...
    def slept_since_last_look(self) -> float: ...
    def busy(self, now: float) -> tuple[BusySpan, ...] | None: ...


class MacSignals:
    def __init__(self, directory: Path | None = None) -> None:
        self._sleep = SleepMeter()
        self._dir = directory

    def idle_seconds(self) -> float:
        return idle_seconds()

    def is_locked(self) -> bool:
        return is_locked()

    def slept_since_last_look(self) -> float:
        return self._sleep.slept_since_last_look()

    def busy(self, now: float) -> tuple[BusySpan, ...] | None:
        """Read busy/free spans only from ``busy.json`` (never any calendar source; FR-002)."""
        if self._dir is None:
            return None
        return read_busy_json(self._dir, now=now)


class Loop:
    def __init__(
        self,
        directory: Path,
        signals: Signals,
        *,
        nudger: Callable[[], Nudger] = pick,
        tz: tzinfo | None = None,
        coin: Coin | None = None,
    ) -> None:
        self._dir = directory
        self._signals = signals
        self._nudger = nudger
        self._tz = tz
        self._coin = coin
        self._slept = 0.0
        self._expired_on = ""

    def round(self, now: float) -> None:
        """One look. An exception leaves the store as it was, and the next look goes on from it."""
        self._slept += self._signals.slept_since_last_look()
        config = load_config(self._dir)
        with locked(self._dir), PaceStore(self._dir) as store:
            if config.h1_scored_at is None:
                existing_h1 = store.load_h1_result()
                if existing_h1 is not None:
                    _, scored_at = existing_h1
                    config = dataclasses.replace(
                        config,
                        settings=dataclasses.replace(config.settings, hold_back_pairs=False),
                        h1_scored_at=scored_at,
                    )
                    save_config(self._dir, config)
            self._expire_once_a_day(store, now, config)
            stored = store.load_state()
            if stored.off:
                self._slept = 0.0
                return  # and nothing was read
            paused = stored.paused_until is not None and stored.paused_until > now
            settings = config.settings
            hold_back_allowed = (
                config.h1_active
                and config.h1_started_at is not None
                and config.h1_scored_at is None
                and config.h1_started_at <= now < config.h1_started_at + H1_HORIZON_SECONDS
            )
            if settings.hold_back_pairs and not hold_back_allowed:
                settings = dataclasses.replace(settings, hold_back_pairs=False)
            rules = PaceRules(settings, state=stored.state, tz=self._tz, coin=self._coin)
            result = rules.step(
                Sample(
                    now=now,
                    idle_seconds=self._signals.idle_seconds(),
                    locked=self._signals.is_locked(),
                    busy=self._signals.busy(now),
                    paused=paused,
                    slept_seconds=self._slept,
                )
            )
            decision = result.decision
            sends = decision is not None and decision.action == "send"
            on_screen = stored.active_nudge_id
            take_back = on_screen if result.recall or sends else None
            nudge_id = new_id() if sends else None if take_back else on_screen
            store.apply_step(
                now,
                result,
                state=rules.state,
                status=None if decision is None else "failed" if sends else "held back",
                paused_until=stored.paused_until if paused else None,
                active_nudge_id=nudge_id,
                off=False,
            )
            self._slept = 0.0
            if result.unknown_gap is not None:
                self._log(store, "unknown_gap", now)
            if decision is not None and not sends:
                self._log(store, "nudge_held_back", now)

        nudger = self._nudger() if take_back or sends else None
        if nudger and take_back:
            nudger.recall(take_back)
        if nudger and decision and sends and nudge_id:
            self._show(nudger, decision, nudge_id)

    def _show(self, nudger: Nudger, decision: Decision, nudge_id: str) -> None:
        handed_over = nudger.show(decision.rule, nudge_id)
        try:
            overtaken = self._settle(decision, nudge_id, handed_over)
        except Exception:
            nudger.recall(nudge_id)  # whether it was overtaken is not known: better no dog
            raise
        if handed_over and overtaken:
            nudger.recall(nudge_id)

    def _settle(self, decision: Decision, nudge_id: str, handed_over: bool) -> bool:
        """Store how the hand-over went. True if somebody took the nudge back meanwhile."""
        with locked(self._dir):
            if not (self._dir / DB_NAME).exists():
                return True  # `forget` came in between: don't make a new store
            return self._settle_in(decision, nudge_id, handed_over)

    def _settle_in(self, decision: Decision, nudge_id: str, handed_over: bool) -> bool:
        with PaceStore(self._dir) as store:
            if handed_over:
                known = store.confirm_sent(decision.at)
                if known:
                    self._log(store, "nudge_sent", decision.at)
            stored = store.load_state()
            if stored.active_nudge_id != nudge_id:
                return True
            if not handed_over:
                store.save_state(
                    dataclasses.replace(stored.state, nudge_on_screen=False),
                    paused_until=stored.paused_until,
                    active_nudge_id=None,
                    off=stored.off,
                )
                self._log(store, "nudge_failed", decision.at)
        return False

    def _expire_once_a_day(self, store: PaceStore, now: float, config: PaceConfig) -> None:
        today = datetime.fromtimestamp(now, self._tz).strftime("%Y-%m-%d")
        if today != self._expired_on:
            store.expire(now, config=config, tz=self._tz)
            self._expired_on = today

    def _log(self, store: PaceStore, event: LogEvent, now: float) -> None:
        store.log_event(event, now=now, tz=self._tz)


@contextmanager
def only_one(directory: Path) -> Iterator[None]:
    """Two loops would count every minute twice."""
    ensure_pace_dir(directory)
    fd = os.open(directory / RUN_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("pace is already running") from None
        yield
    finally:
        os.close(fd)


def run(
    directory: Path,
    *,
    signals: Signals | None = None,
    clock: Callable[[], float] = time.time,
    wait: Callable[[float], None] = time.sleep,
    nudger: Callable[[], Nudger] = pick,
) -> None:
    """Until stopped. A minute that can't be read is skipped; the rules then see a gap."""
    with only_one(directory):
        loop = Loop(directory, signals or MacSignals(directory), nudger=nudger)
        trouble = ""
        while True:
            try:
                loop.round(clock())
                trouble = ""
            except (
                Busy,
                StoreUnreadable,
                SignalUnavailable,
                sqlite3.Error,
                ValueError,
                OSError,
            ) as error:
                # The kind only: a message might hold a path. Once, not every minute.
                if type(error).__name__ != trouble:
                    trouble = type(error).__name__
                    print(f"pace: a minute was skipped ({trouble})", file=sys.stderr, flush=True)
            wait(MINUTE - clock() % MINUTE)
