"""Owner-only SQLite store, status, why, retention, and forget for pace (FR-012, FR-015..FR-017).

Keeps only the three SPEC 0.3 FR-015 tables:
- ``decisions``: time, rule, status, delayed, active_step, breaks_today, next_break,
  next_break_unknown.
- ``paused_days``: dates paused or turned off (NFR-004).
- ``current_state``: one overwritten row (``id = 1``) with explicit typed columns, omitting the
  five ``last_decision_*`` fields (hydrated on load from the latest row of ``decisions`` so stale
  decision timestamps never outlive FR-016 retention).

SQLite uses ``PRAGMA secure_delete = ON`` and ``VACUUM`` on expiry. On copy-on-write filesystems
such as APFS, deleting a file does not guarantee physical block overwrite, and backups may keep
older copies.

Zero network, window, or sibling-ypka dependencies live here.
"""

from __future__ import annotations

import fcntl
import math
import os
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Literal, get_args

from ypka.pace.calendar_busy import (
    BUSY_FILE,
    MAX_BUSY_FUTURE_SECONDS,
    read_busy_written_at,
)
from ypka.pace.config import (
    H1_HORIZON_SECONDS,
    LOCK_FILE,
    PaceConfig,
    assert_readable_dir,
    ensure_pace_dir,
    has_marker,
    load_config,
)
from ypka.pace.public import PublicH1Summary
from ypka.pace.rules import explain
from ypka.pace.types import (
    Decision,
    DecisionAction,
    DecisionStatus,
    Rule,
    State,
    StepResult,
)

DB_NAME = "pace.db"
LOGS_DIR = "logs"
SECONDS_PER_DAY = 86_400.0
H1_POST_SCORE_RETENTION_DAYS = 14
H1_UNSCORED_GRACE_DAYS = 28
ANNOYANCE_WINDOW_DAYS = 7
ANNOYANCE_THRESHOLD_DAYS = 3
DEFAULT_LOCK_TIMEOUT = 2.0

PauseKind = Literal["paused", "off"]
LogEvent = Literal[
    "started",
    "stopped",
    "paused",
    "resumed",
    "turned_off",
    "expired",
    "nudge_sent",
    "nudge_held_back",
    "nudge_failed",
    "nudge_recalled",
    "calendar_unavailable",
    "unknown_gap",
    "annoyance_stop",
]
LOG_EVENTS: frozenset[str] = frozenset(get_args(LogEvent))

SIDE_FILES = tuple(f"{DB_NAME}-{kind}" for kind in ("wal", "shm", "journal"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    time REAL NOT NULL,
    rule TEXT NOT NULL CHECK (rule IN ('first', 'firm')),
    status TEXT NOT NULL CHECK (status IN ('sent', 'held back', 'failed')),
    delayed INTEGER NOT NULL CHECK (delayed IN (0, 1)),
    active_step INTEGER NOT NULL CHECK (active_step >= 0),
    breaks_today INTEGER NOT NULL CHECK (breaks_today >= 0),
    next_break REAL,
    next_break_unknown INTEGER NOT NULL DEFAULT 0 CHECK (next_break_unknown IN (0, 1)),
    CHECK (NOT (next_break IS NOT NULL AND next_break_unknown = 1))
);

CREATE TABLE IF NOT EXISTS paused_days (
    day TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('paused', 'off'))
);

CREATE TABLE IF NOT EXISTS current_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    day TEXT NOT NULL,
    last_tick REAL,
    last_input_at REAL,
    active_seconds REAL NOT NULL CHECK (active_seconds >= 0),
    away_seconds REAL NOT NULL CHECK (away_seconds >= 0),
    away_start REAL,
    in_break INTEGER NOT NULL CHECK (in_break IN (0, 1)),
    break_started_at REAL,
    first_fired INTEGER NOT NULL CHECK (first_fired IN (0, 1)),
    firm_fired INTEGER NOT NULL CHECK (firm_fired IN (0, 1)),
    first_delayed INTEGER NOT NULL CHECK (first_delayed IN (0, 1)),
    firm_delayed INTEGER NOT NULL CHECK (firm_delayed IN (0, 1)),
    nudge_on_screen INTEGER NOT NULL CHECK (nudge_on_screen IN (0, 1)),
    first_decisions_today INTEGER NOT NULL CHECK (first_decisions_today >= 0),
    firm_nudges_today INTEGER NOT NULL CHECK (firm_nudges_today >= 0),
    breaks_today INTEGER NOT NULL CHECK (breaks_today >= 0),
    pair_next TEXT CHECK (pair_next IS NULL OR pair_next IN ('send', 'hold_back')),
    calendar_available INTEGER NOT NULL CHECK (calendar_available IN (0, 1)),
    last_hold_reason TEXT NOT NULL,
    paused_until REAL,
    active_nudge_id TEXT,
    off INTEGER NOT NULL DEFAULT 0 CHECK (off IN (0, 1))
);

CREATE TABLE IF NOT EXISTS h1_result (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    scored_at REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('shown', 'refuted', 'not shown')),
    lift_points REAL,
    ci_low_points REAL,
    ci_high_points REAL,
    stopped_by_nfr004 INTEGER NOT NULL CHECK (stopped_by_nfr004 IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_decisions_time ON decisions (time);
"""


class Busy(RuntimeError):
    """Another pace command holds the store lock."""


class StoreUnreadable(RuntimeError):
    """The pace store exists but cannot be read (damaged or locked)."""


@dataclass(frozen=True, slots=True)
class StoredDecision:
    """One row from the ``decisions`` table (FR-015)."""

    time: float
    rule: Rule
    status: DecisionStatus
    delayed: bool
    active_step: int
    breaks_today: int
    next_break: float | None
    next_break_unknown: bool


@dataclass(frozen=True, slots=True)
class StoredState:
    """Loaded ``current_state`` row together with runtime controls."""

    state: State
    paused_until: float | None
    active_nudge_id: str | None
    off: bool


@contextmanager
def locked(directory: Path, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> Iterator[None]:
    """Exclusive owner-only lock for pace store mutations; waits up to ``timeout`` seconds."""
    ensure_pace_dir(directory)
    lock_path = directory / LOCK_FILE
    if lock_path.is_symlink():
        raise ValueError("pace lock file must not be a symlink")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Busy("another pace run is in progress") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


def _open_private_db(directory: Path) -> sqlite3.Connection:
    ensure_pace_dir(directory)
    path = directory / DB_NAME
    if path.is_symlink():
        raise ValueError("pace database must not be a symlink")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    os.close(fd)
    try:
        db = sqlite3.connect(path)
        db.execute("PRAGMA secure_delete = ON")
        db.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    return db


def _unlink_regular(path: Path) -> bool:
    """Delete a regular file (never following symlinks)."""
    if path.is_symlink() or not path.exists():
        return False
    path.unlink()
    return True


def _validate_day(day: str) -> str:
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError("day must be an ISO YYYY-MM-DD date") from None
    return day


def _status_to_action(status: DecisionStatus) -> DecisionAction:
    return "hold_back" if status == "held back" else "send"


def _ensure_private_subdir(directory: Path) -> None:
    if directory.is_symlink():
        raise ValueError("pace logs directory must not be a symlink")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("pace logs directory must not be a symlink")
    if stat.S_IMODE(directory.stat().st_mode) != 0o700:
        directory.chmod(0o700)


class PaceStore:
    """Owner-only SQLite store for pace decisions, pause days, and current state."""

    def __init__(self, directory: Path) -> None:
        self._dir = directory
        self._db = _open_private_db(directory)
        try:
            with self._db:
                self._db.executescript(SCHEMA)
        except sqlite3.Error:
            self._db.close()
            raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None

    def __enter__(self) -> PaceStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def directory(self) -> Path:
        return self._dir

    def close(self) -> None:
        self._db.close()

    def latest_decision(self) -> StoredDecision | None:
        """Return the most recent decision row, or ``None`` if empty."""
        row = self._db.execute(
            "SELECT time, rule, status, delayed, active_step, breaks_today,"
            " next_break, next_break_unknown"
            " FROM decisions ORDER BY time DESC, rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return StoredDecision(
            time=float(row[0]),
            rule=row[1],
            status=row[2],
            delayed=bool(row[3]),
            active_step=int(row[4]),
            breaks_today=int(row[5]),
            next_break=float(row[6]) if row[6] is not None else None,
            next_break_unknown=bool(row[7]),
        )

    def decisions(self, *, since: float | None = None) -> list[StoredDecision]:
        """Return stored decisions ordered chronologically."""
        if since is None:
            rows = self._db.execute(
                "SELECT time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown"
                " FROM decisions ORDER BY time ASC, rowid ASC"
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown"
                " FROM decisions WHERE time >= ? ORDER BY time ASC, rowid ASC",
                (since,),
            ).fetchall()
        return [
            StoredDecision(
                time=float(r[0]),
                rule=r[1],
                status=r[2],
                delayed=bool(r[3]),
                active_step=int(r[4]),
                breaks_today=int(r[5]),
                next_break=float(r[6]) if r[6] is not None else None,
                next_break_unknown=bool(r[7]),
            )
            for r in rows
        ]

    def load_state(self) -> StoredState:
        """Load the overwritten ``current_state`` row and hydrate ``last_decision_*``."""
        row = self._db.execute(
            "SELECT day, last_tick, last_input_at, active_seconds, away_seconds, away_start,"
            " in_break, break_started_at, first_fired, firm_fired, first_delayed, firm_delayed,"
            " nudge_on_screen, first_decisions_today, firm_nudges_today, breaks_today, pair_next,"
            " calendar_available, last_hold_reason, paused_until, active_nudge_id, off"
            " FROM current_state WHERE id = 1"
        ).fetchone()
        if row is None:
            return StoredState(state=State(), paused_until=None, active_nudge_id=None, off=False)
        data: dict[str, object] = {
            "day": row[0],
            "last_tick": row[1],
            "last_input_at": row[2],
            "active_seconds": row[3],
            "away_seconds": row[4],
            "away_start": row[5],
            "in_break": bool(row[6]),
            "break_started_at": row[7],
            "first_fired": bool(row[8]),
            "firm_fired": bool(row[9]),
            "first_delayed": bool(row[10]),
            "firm_delayed": bool(row[11]),
            "nudge_on_screen": bool(row[12]),
            "first_decisions_today": row[13],
            "firm_nudges_today": row[14],
            "breaks_today": row[15],
            "pair_next": row[16],
            "calendar_available": bool(row[17]),
            "last_hold_reason": row[18],
        }
        latest = self.latest_decision()
        if latest is not None:
            data["last_decision_rule"] = latest.rule
            data["last_decision_at"] = latest.time
            data["last_decision_action"] = _status_to_action(latest.status)
            data["last_decision_delayed"] = latest.delayed
            data["last_decision_active_step"] = latest.active_step
        paused_until = float(row[19]) if row[19] is not None else None
        active_nudge_id = str(row[20]) if row[20] is not None else None
        return StoredState(
            state=State.from_dict(data),
            paused_until=paused_until,
            active_nudge_id=active_nudge_id,
            off=bool(row[21]),
        )

    def save_state(
        self,
        state: State,
        *,
        paused_until: float | None,
        active_nudge_id: str | None,
        off: bool,
    ) -> None:
        """Overwrite the single ``current_state`` row (FR-015).

        ``paused_until``, ``active_nudge_id``, and ``off`` are required so callers cannot
        silently clear an active pause or off state.
        """
        with self._db:
            self._save_state_in_tx(
                state, paused_until=paused_until, active_nudge_id=active_nudge_id, off=off
            )

    def _save_state_in_tx(
        self,
        state: State,
        *,
        paused_until: float | None,
        active_nudge_id: str | None,
        off: bool,
    ) -> None:
        if paused_until is not None and not math.isfinite(paused_until):
            raise ValueError("paused_until must be finite")
        self._db.execute(
            "INSERT OR REPLACE INTO current_state ("
            " id, day, last_tick, last_input_at, active_seconds, away_seconds, away_start,"
            " in_break, break_started_at, first_fired, firm_fired, first_delayed, firm_delayed,"
            " nudge_on_screen, first_decisions_today, firm_nudges_today, breaks_today, pair_next,"
            " calendar_available, last_hold_reason, paused_until, active_nudge_id, off"
            ") VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                state.day,
                state.last_tick,
                state.last_input_at,
                state.active_seconds,
                state.away_seconds,
                state.away_start,
                int(state.in_break),
                state.break_started_at,
                int(state.first_fired),
                int(state.firm_fired),
                int(state.first_delayed),
                int(state.firm_delayed),
                int(state.nudge_on_screen),
                state.first_decisions_today,
                state.firm_nudges_today,
                state.breaks_today,
                state.pair_next,
                int(state.calendar_available),
                state.last_hold_reason,
                paused_until,
                active_nudge_id,
                int(off),
            ),
        )

    def record_decision(self, decision: Decision, status: DecisionStatus) -> None:
        """Insert one decision row (FR-014, FR-015)."""
        with self._db:
            self._record_decision_in_tx(decision, status)

    def _record_decision_in_tx(self, decision: Decision, status: DecisionStatus) -> None:
        self._db.execute(
            "INSERT INTO decisions ("
            " time, rule, status, delayed, active_step, breaks_today,"
            " next_break, next_break_unknown"
            ") VALUES (?, ?, ?, ?, ?, ?, NULL, 0)",
            (
                decision.at,
                decision.rule,
                status,
                int(decision.delayed),
                decision.active_step_minutes,
                decision.breaks_today,
            ),
        )

    def confirm_sent(self, decided_at: float) -> bool:
        """A nudge is stored as ``failed`` until it was handed over. False if it is gone."""
        with self._db:
            return (
                self._db.execute(
                    "UPDATE decisions SET status = 'sent' WHERE time = ? AND status = 'failed'",
                    (decided_at,),
                ).rowcount
                > 0
            )

    def record_break(self, break_started_at: float, *, detected_at: float) -> int:
        """Fill ``next_break`` on open decisions that completed before ``detected_at`` (NFR-001)."""
        with self._db:
            return self._record_break_in_tx(break_started_at, detected_at=detected_at)

    def _record_break_in_tx(self, break_started_at: float, *, detected_at: float) -> int:
        if not math.isfinite(break_started_at) or not math.isfinite(detected_at):
            raise ValueError("break timestamps must be finite")
        return self._db.execute(
            "UPDATE decisions SET next_break = ?"
            " WHERE next_break IS NULL AND next_break_unknown = 0 AND time <= ?",
            (break_started_at, detected_at),
        ).rowcount

    def mark_unknown_gap(
        self, gap_start: float, gap_end: float, *, settle_seconds: float = 15 * 60.0
    ) -> int:
        """Mark open decisions whose settlement window overlaps an unknown gap (FR-015, NFR-001)."""
        with self._db:
            return self._mark_unknown_gap_in_tx(gap_start, gap_end, settle_seconds=settle_seconds)

    def _mark_unknown_gap_in_tx(
        self, gap_start: float, gap_end: float, *, settle_seconds: float = 15 * 60.0
    ) -> int:
        if not math.isfinite(gap_start) or not math.isfinite(gap_end):
            raise ValueError("gap timestamps must be finite")
        lo, hi = min(gap_start, gap_end), max(gap_start, gap_end)
        return self._db.execute(
            "UPDATE decisions SET next_break_unknown = 1"
            " WHERE next_break IS NULL AND next_break_unknown = 0"
            " AND time <= ? AND (time + ?) >= ?",
            (hi, settle_seconds, lo),
        ).rowcount

    def apply_step(
        self,
        sample_now: float,
        result: StepResult,
        *,
        state: State,
        status: DecisionStatus | None,
        paused_until: float | None,
        active_nudge_id: str | None,
        off: bool,
        settle_seconds: float = 15 * 60.0,
    ) -> None:
        """Atomically persist one rules step: unknown gap, break backfill, decision, and state."""
        if result.decision is not None and status is None:
            raise ValueError("status is required when result.decision is present")
        with self._db:
            if result.unknown_gap is not None:
                self._mark_unknown_gap_in_tx(
                    result.unknown_gap[0],
                    result.unknown_gap[1],
                    settle_seconds=settle_seconds,
                )
            if result.break_started_at is not None:
                self._record_break_in_tx(result.break_started_at, detected_at=sample_now)
            if result.decision is not None and status is not None:
                self._record_decision_in_tx(result.decision, status)
            self._save_state_in_tx(
                state, paused_until=paused_until, active_nudge_id=active_nudge_id, off=off
            )

    def save_h1_result(self, summary: PublicH1Summary, *, scored_at: float) -> None:
        """Persist the single publishable H1 summary row (SPEC 0.7, D9)."""
        if not math.isfinite(scored_at):
            raise ValueError("scored_at must be finite")
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO h1_result"
                " (id, scored_at, outcome, lift_points, ci_low_points, ci_high_points,"
                " stopped_by_nfr004)"
                " VALUES (1, ?, ?, ?, ?, ?, ?)",
                (
                    scored_at,
                    summary.outcome,
                    summary.lift_points,
                    summary.ci_low_points,
                    summary.ci_high_points,
                    int(summary.stopped_by_nfr004),
                ),
            )

    def load_h1_result(self) -> tuple[PublicH1Summary, float] | None:
        """Return ``(PublicH1Summary, scored_at)`` if H1 has been scored, else ``None``."""
        row = self._db.execute(
            "SELECT scored_at, outcome, lift_points, ci_low_points, ci_high_points,"
            " stopped_by_nfr004 FROM h1_result WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return (
            PublicH1Summary(
                outcome=row[1],
                lift_points=float(row[2]) if row[2] is not None else None,
                ci_low_points=float(row[3]) if row[3] is not None else None,
                ci_high_points=float(row[4]) if row[4] is not None else None,
                stopped_by_nfr004=bool(row[5]),
            ),
            float(row[0]),
        )

    def record_pause_day(self, day: str, kind: PauseKind = "paused") -> None:
        """Record a date the owner paused or turned pace off (FR-015, NFR-004)."""
        _validate_day(day)
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO paused_days (day, kind) VALUES (?, ?)", (day, kind)
            )

    def paused_days(self) -> list[tuple[str, PauseKind]]:
        """Return all stored pause/off dates ordered chronologically."""
        rows = self._db.execute("SELECT day, kind FROM paused_days ORDER BY day ASC").fetchall()
        return [(str(r[0]), r[1]) for r in rows]

    def paused_days_in_window(
        self, today: str, *, window_days: int = ANNOYANCE_WINDOW_DAYS
    ) -> list[tuple[str, PauseKind]]:
        """Return pause/off dates in the inclusive rolling ``window_days`` ending on ``today``."""
        end = date.fromisoformat(_validate_day(today))
        start = (end - timedelta(days=window_days - 1)).isoformat()
        rows = self._db.execute(
            "SELECT day, kind FROM paused_days WHERE day >= ? AND day <= ? ORDER BY day ASC",
            (start, today),
        ).fetchall()
        return [(str(r[0]), r[1]) for r in rows]

    def annoyance_triggered(
        self,
        today: str,
        *,
        threshold: int = ANNOYANCE_THRESHOLD_DAYS,
        window_days: int = ANNOYANCE_WINDOW_DAYS,
    ) -> bool:
        """True if the owner paused or turned pace off on ``threshold`` days of any 7 (NFR-004)."""
        return len(self.paused_days_in_window(today, window_days=window_days)) >= threshold

    def log_event(self, event: LogEvent, *, now: float, tz: tzinfo | None = None) -> Path:
        """Append one fixed-vocabulary event to the owner-only daily log (FR-002, FR-016).

        Free-form strings are refused so calendar names or exception texts can never be logged.
        """
        if event not in LOG_EVENTS:
            raise ValueError("unknown pace log event")
        day = datetime.fromtimestamp(now, tz).strftime("%Y-%m-%d")
        logs_dir = self._dir / LOGS_DIR
        _ensure_private_subdir(logs_dir)
        path = logs_dir / f"{day}.log"
        if path.is_symlink():
            raise ValueError("pace log file must not be a symlink")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (event + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        return path

    def expire(
        self,
        now: float,
        *,
        config: PaceConfig | None = None,
        tz: tzinfo | None = None,
    ) -> tuple[int, int]:
        """Delete rows, expired ``current_state``, and log files past retention (FR-016).

        Also deletes ``busy.json`` (and stale ``busy.json.tmp*`` files) more than 1 day old,
        even while H1 holds decision rows.

        Returns ``(deleted_rows, deleted_log_files)``.
        """
        if not has_marker(self._dir):
            raise ValueError("refusing to expire directory without .ypka-pace marker")
        _expire_busy_files(self._dir, now=now)
        cfg = config or PaceConfig()
        cutoff = _retention_cutoff(now, cfg)
        if cutoff is None:
            return 0, 0
        cutoff_day = datetime.fromtimestamp(cutoff, tz).strftime("%Y-%m-%d")
        with self._db:
            deleted = self._db.execute("DELETE FROM decisions WHERE time < ?", (cutoff,)).rowcount
            deleted += self._db.execute(
                "DELETE FROM paused_days WHERE day < ?", (cutoff_day,)
            ).rowcount
            state_row = self._db.execute(
                "SELECT last_tick, last_input_at, paused_until, off FROM current_state WHERE id = 1"
            ).fetchone()
            if state_row is not None:
                last_tick, last_input_at, paused_until, off_flag = state_row
                latest_ts = max(
                    (ts for ts in (last_tick, last_input_at) if ts is not None),
                    default=None,
                )
                if latest_ts is not None and latest_ts < cutoff:
                    keep_pause = paused_until if (paused_until and paused_until > now) else None
                    keep_off = bool(off_flag)
                    if keep_off or keep_pause is not None:
                        self._save_state_in_tx(
                            State(),
                            paused_until=keep_pause,
                            active_nudge_id=None,
                            off=keep_off,
                        )
                    else:
                        self._db.execute("DELETE FROM current_state WHERE id = 1")
                    deleted += 1
        if deleted:
            self._db.execute("VACUUM")
        logs_deleted = _expire_logs(self._dir, cutoff_day)
        return deleted, logs_deleted


def _retention_cutoff(now: float, config: PaceConfig) -> float | None:
    if config.h1_active and (config.h1_started_at is not None or config.h1_scored_at is not None):
        deadlines: list[float] = []
        if config.h1_scored_at is not None:
            deadlines.append(config.h1_scored_at + H1_POST_SCORE_RETENTION_DAYS * SECONDS_PER_DAY)
        if config.h1_started_at is not None:
            deadlines.append(
                config.h1_started_at + H1_HORIZON_SECONDS + H1_UNSCORED_GRACE_DAYS * SECONDS_PER_DAY
            )
        if now < min(deadlines):
            return None
    return now - config.retention_days * SECONDS_PER_DAY


def _is_pace_log(entry: Path) -> bool:
    """Whether the name matches pace's daily log naming, ``YYYY-MM-DD.log``."""
    try:
        return entry.name == f"{date.fromisoformat(entry.stem).isoformat()}.log"
    except ValueError:
        return False


def _is_busy_file(name: str) -> bool:
    return name == BUSY_FILE or name == f"{BUSY_FILE}.tmp" or name.startswith(f"{BUSY_FILE}.tmp.")


def remove_busy_files(directory: Path) -> bool:
    """Delete ``busy.json`` and leftover ``busy.json.tmp*`` regular files (FR-016).

    Refuses any directory without pace's ``.ypka-pace`` marker and never follows symlinks.
    """
    if directory.is_symlink() or not directory.is_dir() or not has_marker(directory):
        return False
    removed = False
    for entry in sorted(directory.iterdir()):
        if (
            _is_busy_file(entry.name)
            and not entry.is_symlink()
            and entry.is_file()
            and _unlink_regular(entry)
        ):
            removed = True
    return removed


def _expire_busy_files(directory: Path, *, now: float) -> int:
    """Delete ``busy.json`` (and stale ``busy.json.tmp*``) more than 1 day old (FR-016)."""
    if not math.isfinite(now) or directory.is_symlink() or not has_marker(directory):
        return 0
    removed = 0
    for entry in sorted(directory.iterdir()):
        if not _is_busy_file(entry.name) or entry.is_symlink():
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if entry.name == BUSY_FILE:
            written_at = read_busy_written_at(directory)
            if written_at is not None and written_at <= now + MAX_BUSY_FUTURE_SECONDS:
                age = now - written_at
            else:
                age = now - st.st_mtime
        else:
            age = now - st.st_mtime
        if age > SECONDS_PER_DAY and _unlink_regular(entry):
            removed += 1
    return removed


def _expire_logs(directory: Path, cutoff_day: str) -> int:
    if not has_marker(directory):
        raise ValueError("refusing to expire logs without .ypka-pace marker")
    removed = 0
    logs_dir = directory / LOGS_DIR
    if logs_dir.is_dir() and not logs_dir.is_symlink():
        for entry in sorted(logs_dir.iterdir()):
            if not _is_pace_log(entry) or entry.is_symlink():
                continue
            if entry.stem < cutoff_day and _unlink_regular(entry):
                removed += 1
    return removed


def _peek_before_forgetting(directory: Path) -> tuple[bool, bool, str | None]:
    """Return ``(is_off, has_data_to_forget, active_nudge_id)`` before unlinking ``pace.db``."""
    db_path = directory / DB_NAME
    if db_path.is_symlink() or not db_path.is_file():
        return False, False, None
    try:
        db = _open_readonly_db(directory)
    except StoreUnreadable:
        return False, True, None
    if db is None:
        return False, False, None
    try:
        row = db.execute(
            "SELECT day, last_tick, last_input_at, active_seconds, away_seconds,"
            " paused_until, active_nudge_id, off"
            " FROM current_state WHERE id = 1"
        ).fetchone()
        dec_count = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
        pause_count = db.execute("SELECT COUNT(*) FROM paused_days").fetchone()[0]
        try:
            h1_count = db.execute("SELECT COUNT(*) FROM h1_result").fetchone()[0]
        except sqlite3.Error:
            h1_count = 0
    except sqlite3.Error:
        return False, True, None
    finally:
        db.close()

    if row is None:
        return False, True, None
    day, last_tick, last_input, active_s, away_s, paused_until, nudge_id, off_flag = row
    is_off = bool(off_flag)
    only_off = (
        is_off
        and dec_count == 0
        and pause_count == 0
        and h1_count == 0
        and day == ""
        and last_tick is None
        and last_input is None
        and active_s == 0.0
        and away_s == 0.0
        and paused_until is None
        and nudge_id is None
    )
    return is_off, not only_off, None if nudge_id is None else str(nudge_id)


def forget(directory: Path, *, timeout: float = DEFAULT_LOCK_TIMEOUT) -> bool:
    """``forget_all`` for a caller that has no nudge to recall."""
    return forget_all(directory, timeout=timeout)[0]


def forget_all(
    directory: Path, *, timeout: float = DEFAULT_LOCK_TIMEOUT
) -> tuple[bool, str | None]:
    """Immediately delete pace's store and logs while keeping ``settings.toml``, ``lock``, and
    the ``.ypka-pace`` marker.

    If pace was turned off, a fresh empty store is recreated with ``off = True`` only (no old
    timestamps or records remain). Refuses any non-pace directory (missing ``.ypka-pace`` marker)
    and takes the lock first. Pause days go
    too, on purpose: the owner asked for everything. Returns whether
    anything was deleted (FR-016), and the nudge that the caller now has to recall.
    """
    if directory.is_symlink():
        raise ValueError("pace directory must not be a symlink")
    if not directory.exists():
        return False, None
    if not directory.is_dir():
        raise ValueError("pace path is not a directory")
    if not has_marker(directory):
        assert_readable_dir(directory)
        return False, None

    with locked(directory, timeout=timeout):
        was_off, db_has_data, nudge_id = _peek_before_forgetting(directory)
        logs_removed = False
        logs_dir = directory / LOGS_DIR
        if logs_dir.is_dir() and not logs_dir.is_symlink():
            for entry in sorted(logs_dir.iterdir()):
                if _is_pace_log(entry) and _unlink_regular(entry):
                    logs_removed = True
            if not any(logs_dir.iterdir()):
                logs_dir.rmdir()
        busy_files = [
            entry
            for entry in directory.iterdir()
            if _is_busy_file(entry.name) and not entry.is_symlink() and entry.is_file()
        ]
        left_behind = any((directory / name).is_file() for name in SIDE_FILES) or bool(busy_files)
        if not db_has_data and not logs_removed and not left_behind:
            return False, None
        removed = logs_removed
        for entry in busy_files:
            if _unlink_regular(entry):
                removed = True
        for name in (*SIDE_FILES, DB_NAME):  # an interrupted run must not leave only these
            if _unlink_regular(directory / name):
                removed = True
        if was_off:
            with PaceStore(directory) as fresh:
                fresh.save_state(State(), paused_until=None, active_nudge_id=None, off=True)
        return removed, nudge_id


def _open_readonly_db(directory: Path) -> sqlite3.Connection | None:
    path = directory / DB_NAME
    if path.is_symlink():
        raise StoreUnreadable("pace store cannot be read (symlink)")
    if not path.exists():
        return None
    if not path.is_file():
        raise StoreUnreadable("pace store cannot be read")
    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None


def _read_snapshot(
    directory: Path,
) -> tuple[StoredState, StoredDecision | None, list[tuple[str, PauseKind]], float | None] | None:
    assert_readable_dir(directory)
    db = _open_readonly_db(directory)
    if db is None:
        return None
    try:
        row = db.execute(
            "SELECT day, last_tick, last_input_at, active_seconds, away_seconds, away_start,"
            " in_break, break_started_at, first_fired, firm_fired, first_delayed, firm_delayed,"
            " nudge_on_screen, first_decisions_today, firm_nudges_today, breaks_today, pair_next,"
            " calendar_available, last_hold_reason, paused_until, active_nudge_id, off"
            " FROM current_state WHERE id = 1"
        ).fetchone()
        latest_row = db.execute(
            "SELECT time, rule, status, delayed, active_step, breaks_today,"
            " next_break, next_break_unknown"
            " FROM decisions ORDER BY time DESC, rowid DESC LIMIT 1"
        ).fetchone()
        pause_rows = db.execute("SELECT day, kind FROM paused_days ORDER BY day ASC").fetchall()
        has_h1 = (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'h1_result'"
            ).fetchone()
            is not None
        )
        h1_row = (
            db.execute("SELECT scored_at FROM h1_result WHERE id = 1").fetchone()
            if has_h1
            else None
        )
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    finally:
        db.close()

    h1_scored_at = float(h1_row[0]) if h1_row is not None else None
    latest: StoredDecision | None = None
    if latest_row is not None:
        latest = StoredDecision(
            time=float(latest_row[0]),
            rule=latest_row[1],
            status=latest_row[2],
            delayed=bool(latest_row[3]),
            active_step=int(latest_row[4]),
            breaks_today=int(latest_row[5]),
            next_break=float(latest_row[6]) if latest_row[6] is not None else None,
            next_break_unknown=bool(latest_row[7]),
        )
    if row is None:
        return (
            StoredState(state=State(), paused_until=None, active_nudge_id=None, off=False),
            latest,
            [(str(r[0]), r[1]) for r in pause_rows],
            h1_scored_at,
        )

    data: dict[str, object] = {
        "day": row[0],
        "last_tick": row[1],
        "last_input_at": row[2],
        "active_seconds": row[3],
        "away_seconds": row[4],
        "away_start": row[5],
        "in_break": bool(row[6]),
        "break_started_at": row[7],
        "first_fired": bool(row[8]),
        "firm_fired": bool(row[9]),
        "first_delayed": bool(row[10]),
        "firm_delayed": bool(row[11]),
        "nudge_on_screen": bool(row[12]),
        "first_decisions_today": row[13],
        "firm_nudges_today": row[14],
        "breaks_today": row[15],
        "pair_next": row[16],
        "calendar_available": bool(row[17]),
        "last_hold_reason": row[18],
    }
    if latest is not None:
        data["last_decision_rule"] = latest.rule
        data["last_decision_at"] = latest.time
        data["last_decision_action"] = _status_to_action(latest.status)
        data["last_decision_delayed"] = latest.delayed
        data["last_decision_active_step"] = latest.active_step
    paused_until = float(row[19]) if row[19] is not None else None
    active_nudge_id = str(row[20]) if row[20] is not None else None
    return (
        StoredState(
            state=State.from_dict(data),
            paused_until=paused_until,
            active_nudge_id=active_nudge_id,
            off=bool(row[21]),
        ),
        latest,
        [(str(r[0]), r[1]) for r in pause_rows],
        h1_scored_at,
    )


def _recent_pauses(pauses: list[tuple[str, PauseKind]], today: str) -> list[tuple[str, PauseKind]]:
    end = date.fromisoformat(today)
    start = (end - timedelta(days=ANNOYANCE_WINDOW_DAYS - 1)).isoformat()
    return [(d, k) for d, k in pauses if start <= d <= today]


def status(
    directory: Path,
    *,
    now: float | None = None,
    tz: tzinfo | None = None,
) -> str:
    """Read-only local status on this Mac (FR-003, FR-016, NFR-004). Changes nothing on disk."""
    config = load_config(directory)
    snap = _read_snapshot(directory)
    if snap is None:
        ref_now = now if now is not None else 0.0
        if (
            config.h1_active
            and config.h1_scored_at is None
            and config.h1_started_at is not None
            and ref_now >= config.h1_started_at + H1_HORIZON_SECONDS
        ):
            retention = "H1 is over, please score it (rows expire 4 weeks after H1 ends)"
        else:
            retention = "H1 test active" if config.h1_active else f"{config.retention_days} days"
        return (
            "pace: not started yet (no store)\n"
            "calendar: unavailable (working from input alone)\n"
            f"retention: {retention}"
        )
    stored, _, pauses, db_h1_scored_at = snap
    state = stored.state
    ref_now = now if now is not None else (state.last_tick or 0.0)
    today = (
        datetime.fromtimestamp(ref_now, tz).strftime("%Y-%m-%d")
        if ref_now > 0.0
        else (state.day or "1970-01-01")
    )
    recent_pauses = _recent_pauses(pauses, today) if today != "1970-01-01" else []
    is_paused = stored.paused_until is not None and ref_now < stored.paused_until
    annoyed = len(recent_pauses) >= ANNOYANCE_THRESHOLD_DAYS

    if stored.off:
        mode = "off"
    elif is_paused:
        mode = "paused"
    elif state.in_break:
        mode = "on break"
    elif state.last_tick is None and not state.day:
        mode = "not started yet"
    else:
        mode = "running"

    cal_line = (
        "calendar: connected (busy/free only)"
        if state.calendar_available
        else "calendar: unavailable (working from input alone)"
    )
    active_min = int(state.active_seconds // 60)
    h1_already_scored = config.h1_scored_at is not None or db_h1_scored_at is not None
    h1_waiting_score = (
        config.h1_active
        and not h1_already_scored
        and config.h1_started_at is not None
        and ref_now >= config.h1_started_at + H1_HORIZON_SECONDS
    )
    if h1_waiting_score:
        retention_line = (
            "retention: H1 is over, please score it (rows expire 4 weeks after H1 ends)"
        )
    elif config.h1_active:
        retention_line = "retention: H1 test active (deleted 14 days after scoring)"
    else:
        retention_line = f"retention: {config.retention_days} days"
    lines = [
        f"pace: {mode}",
        cal_line,
        f"active stretch: {active_min} minutes; breaks today: {state.breaks_today};"
        f" decisions today: {state.first_decisions_today} first, {state.firm_nudges_today} firm",
        retention_line,
    ]
    if recent_pauses:
        lines.append(
            f"paused/off in last 7 days: {len(recent_pauses)} day(s)"
            + (" (is it more bother than help? NFR-004)" if annoyed else "")
        )
    return "\n".join(lines)


def why(
    directory: Path,
    *,
    now: float | None = None,
    tz: tzinfo | None = None,
) -> str:
    """Read-only one-sentence explanation of the last nudge or current hold (FR-012)."""
    config = load_config(directory)
    snap = _read_snapshot(directory)
    if snap is None:
        return "Pace has not run yet, so no nudge has been decided."
    stored, latest, pauses, _ = snap
    state = stored.state
    if stored.off:
        return "Pace is turned off until you run resume."
    ref_now = now if now is not None else (state.last_tick or 0.0)
    if ref_now > 0.0:
        today = datetime.fromtimestamp(ref_now, tz).strftime("%Y-%m-%d")
        if len(_recent_pauses(pauses, today)) >= ANNOYANCE_THRESHOLD_DAYS:
            return (
                "Pace is stopped because it was paused or turned off on 3 or more days"
                " of the last 7."
            )
    if stored.paused_until is not None and ref_now < stored.paused_until:
        return "Nudges are held while pace is paused."
    if state.last_tick is None and not state.day and latest is None:
        return "Pace has not run yet, so no nudge has been decided."
    if (
        latest is not None
        and latest.status == "failed"
        and not state.last_hold_reason
        and not state.in_break
        and state.firm_fired
    ):
        mins = config.settings.firm_nudge_minutes
        return f"The {mins}-minute firm break rule tried to nudge, but delivery failed."
    return explain(state, config.settings)
