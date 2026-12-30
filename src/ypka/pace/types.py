"""Plain value objects for pace (FR-002, FR-011, FR-014, FR-015).

No macOS, network, window, or other-module dependencies live here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

Rule = Literal["first", "firm"]
DecisionAction = Literal["send", "hold_back"]
DecisionStatus = Literal["sent", "held back", "failed"]


@dataclass(frozen=True, slots=True)
class BusySpan:
    """One calendar busy interval ``[start, end)`` in epoch seconds.

    By FR-002 this type has ``start`` and ``end`` and no place for any title, place, guest,
    calendar name, or note.
    """

    start: float
    end: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.start) or not math.isfinite(self.end):
            raise ValueError("BusySpan endpoints must be finite timestamps")
        if self.end < self.start:
            raise ValueError("BusySpan end cannot precede start")


@dataclass(frozen=True, slots=True)
class Settings:
    """Configurable thresholds with FR-004..FR-011 defaults."""

    break_minutes: int = 5
    first_nudge_minutes: int = 50
    firm_nudge_minutes: int = 90
    after_busy_minutes: int = 5
    before_busy_minutes: int = 15
    max_first_per_day: int = 6
    max_firm_per_day: int = 3
    quiet_hours: tuple[int, int] | None = (22, 7)
    hold_back_pairs: bool = False
    outcome_window_minutes: int = 10
    max_gap_minutes: int = 3

    def __post_init__(self) -> None:
        if self.break_minutes < 1:
            raise ValueError("break_minutes must be at least 1")
        if self.first_nudge_minutes < 1:
            raise ValueError("first_nudge_minutes must be at least 1")
        if self.firm_nudge_minutes <= self.first_nudge_minutes:
            raise ValueError("firm_nudge_minutes must exceed first_nudge_minutes")
        if self.after_busy_minutes < 0:
            raise ValueError("after_busy_minutes must be non-negative")
        if self.before_busy_minutes < 0:
            raise ValueError("before_busy_minutes must be non-negative")
        if self.max_first_per_day < 0:
            raise ValueError("max_first_per_day must be non-negative")
        if self.max_firm_per_day < 0:
            raise ValueError("max_firm_per_day must be non-negative")
        if self.outcome_window_minutes < 1:
            raise ValueError("outcome_window_minutes must be at least 1")
        if self.max_gap_minutes < 1:
            raise ValueError("max_gap_minutes must be at least 1")
        if self.quiet_hours is not None:
            start_h, end_h = self.quiet_hours
            if not (0 <= start_h < 24 and 0 <= end_h < 24) or start_h == end_h:
                raise ValueError("quiet_hours must be two distinct hours in 0..23")


@dataclass(frozen=True, slots=True)
class Sample:
    """One minute's plain inputs to the rules engine (no OS calls inside rules)."""

    now: float
    idle_seconds: float
    locked: bool = False
    busy: tuple[BusySpan, ...] | None = None
    paused: bool = False
    slept_seconds: float = 0.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.now):
            raise ValueError("now must be a finite timestamp")
        if not math.isfinite(self.idle_seconds) or self.idle_seconds < 0.0:
            raise ValueError("idle_seconds must be finite and non-negative")
        if not math.isfinite(self.slept_seconds) or self.slept_seconds < 0.0:
            raise ValueError("slept_seconds must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class Decision:
    """One break-nudge decision (FR-014, FR-015)."""

    at: float
    rule: Rule
    action: DecisionAction
    delayed: bool
    active_step_minutes: int
    breaks_today: int


@dataclass(frozen=True, slots=True)
class StepResult:
    """Outcome of stepping the rules state machine by one observation."""

    decision: Decision | None
    recall: bool
    break_started_at: float | None
    why: str
    unknown_gap: tuple[float, float] | None = None


@dataclass(slots=True)
class State:
    """Single overwritten current-state row (FR-015: no minute log)."""

    day: str = ""
    last_tick: float | None = None
    last_input_at: float | None = None
    active_seconds: float = 0.0
    away_seconds: float = 0.0
    away_start: float | None = None
    in_break: bool = False
    break_started_at: float | None = None
    first_fired: bool = False
    firm_fired: bool = False
    first_delayed: bool = False
    firm_delayed: bool = False
    nudge_on_screen: bool = False
    first_decisions_today: int = 0
    firm_nudges_today: int = 0
    breaks_today: int = 0
    pair_next: DecisionAction | None = None
    last_decision_rule: Rule | None = None
    last_decision_at: float | None = None
    last_decision_action: DecisionAction | None = None
    last_decision_delayed: bool = False
    last_decision_active_step: int = 0
    calendar_available: bool = False
    last_hold_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "last_tick": self.last_tick,
            "last_input_at": self.last_input_at,
            "active_seconds": self.active_seconds,
            "away_seconds": self.away_seconds,
            "away_start": self.away_start,
            "in_break": self.in_break,
            "break_started_at": self.break_started_at,
            "first_fired": self.first_fired,
            "firm_fired": self.firm_fired,
            "first_delayed": self.first_delayed,
            "firm_delayed": self.firm_delayed,
            "nudge_on_screen": self.nudge_on_screen,
            "first_decisions_today": self.first_decisions_today,
            "firm_nudges_today": self.firm_nudges_today,
            "breaks_today": self.breaks_today,
            "pair_next": self.pair_next,
            "last_decision_rule": self.last_decision_rule,
            "last_decision_at": self.last_decision_at,
            "last_decision_action": self.last_decision_action,
            "last_decision_delayed": self.last_decision_delayed,
            "last_decision_active_step": self.last_decision_active_step,
            "calendar_available": self.calendar_available,
            "last_hold_reason": self.last_hold_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> State:
        pair_next = data.get("pair_next")
        if pair_next not in (None, "send", "hold_back"):
            raise ValueError("invalid pair_next")
        last_rule = data.get("last_decision_rule")
        if last_rule not in (None, "first", "firm"):
            raise ValueError("invalid last_decision_rule")
        last_action = data.get("last_decision_action")
        if last_action not in (None, "send", "hold_back"):
            raise ValueError("invalid last_decision_action")
        return cls(
            day=str(data.get("day", "")),
            last_tick=_opt_float(data.get("last_tick")),
            last_input_at=_opt_float(data.get("last_input_at")),
            active_seconds=_nonneg_float(data.get("active_seconds", 0.0), "active_seconds"),
            away_seconds=_nonneg_float(data.get("away_seconds", 0.0), "away_seconds"),
            away_start=_opt_float(data.get("away_start")),
            in_break=bool(data.get("in_break", False)),
            break_started_at=_opt_float(data.get("break_started_at")),
            first_fired=bool(data.get("first_fired", False)),
            firm_fired=bool(data.get("firm_fired", False)),
            first_delayed=bool(data.get("first_delayed", False)),
            firm_delayed=bool(data.get("firm_delayed", False)),
            nudge_on_screen=bool(data.get("nudge_on_screen", False)),
            first_decisions_today=_nonneg_int(
                data.get("first_decisions_today", 0), "first_decisions_today"
            ),
            firm_nudges_today=_nonneg_int(data.get("firm_nudges_today", 0), "firm_nudges_today"),
            breaks_today=_nonneg_int(data.get("breaks_today", 0), "breaks_today"),
            pair_next=pair_next,
            last_decision_rule=last_rule,
            last_decision_at=_opt_float(data.get("last_decision_at")),
            last_decision_action=last_action,
            last_decision_delayed=bool(data.get("last_decision_delayed", False)),
            last_decision_active_step=_nonneg_int(
                data.get("last_decision_active_step", 0), "last_decision_active_step"
            ),
            calendar_available=bool(data.get("calendar_available", False)),
            last_hold_reason=str(data.get("last_hold_reason", "")),
        )


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    out = float(value)
    if not math.isfinite(out):
        raise ValueError("state timestamp must be finite")
    return out


def _nonneg_float(value: Any, name: str) -> float:
    out = float(value)
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f"{name} must be finite and non-negative")
    return out


def _nonneg_int(value: Any, name: str) -> int:
    out = int(value)
    if out < 0:
        raise ValueError(f"{name} must be non-negative")
    return out
