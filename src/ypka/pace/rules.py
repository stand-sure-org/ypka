"""Pure break-nudge rules state machine (FR-004 through FR-012, NFR-002 pairing).

Takes plain minute-by-minute ``Sample`` values and mutates a single ``State`` row. Contains
zero macOS, network, filesystem, or cross-module calls so invented days run deterministically
with a fake clock.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, tzinfo

from ypka.pace.types import (
    BusySpan,
    Decision,
    DecisionAction,
    Rule,
    Sample,
    Settings,
    State,
    StepResult,
)

Coin = Callable[[], bool]
"""Returns True for ``send`` and False for ``hold_back`` on the first half of a pair."""


def _default_coin() -> bool:
    return secrets.randbelow(2) == 0


class PaceRules:
    """Evaluates FR-004..FR-012 and NFR-002 paired holdback one observation at a time."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        state: State | None = None,
        tz: tzinfo | None = None,
        coin: Coin | None = None,
    ) -> None:
        self._settings = settings or Settings()
        self._state = state if state is not None else State()
        self._tz = tz
        self._coin = coin if coin is not None else _default_coin

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def state(self) -> State:
        return self._state

    def mark_send_failed(self) -> None:
        """Record that a ``send`` decision could not be handed over (FR-014): nothing on screen."""
        self._state.nudge_on_screen = False

    def why(self) -> str:
        """One-sentence explanation of the last nudge or what holds the next one (FR-012)."""
        return explain(self._state, self._settings)

    def step(self, sample: Sample) -> StepResult:
        """Advance state by one minute observation and return any decision or recall."""
        st = self._state
        cfg = self._settings
        now = sample.now
        prev = st.last_tick
        last_input_at = now - sample.idle_seconds
        local_dt = datetime.fromtimestamp(now, self._tz)
        day_str = local_dt.strftime("%Y-%m-%d")

        st.calendar_available = sample.busy is not None
        merged_busy = _merge_spans(sample.busy) if sample.busy is not None else ()
        break_seconds = cfg.break_minutes * 60.0
        max_gap_seconds = cfg.max_gap_minutes * 60.0

        # 1. Backward clock jump (NTP/manual adjustment): treat as unknown gap, do not raise.
        if prev is not None and now < prev:
            if not st.in_break:
                st.away_seconds = 0.0
                st.away_start = None
            st.last_tick = now
            st.last_input_at = last_input_at
            return self._finish_tick(
                sample,
                local_dt,
                merged_busy,
                recall=False,
                break_started_at=None,
                unknown_gap=(now, prev),
                had_input=False,
            )

        if not st.day:
            st.day = day_str
        elif day_str > st.day:
            st.day = day_str
            st.first_decisions_today = 0
            st.firm_nudges_today = 0
            st.breaks_today = 0
            st.pair_next = None

        # 2. First observation ever: initialize without inventing elapsed active time.
        if prev is None:
            if sample.locked:
                away = sample.idle_seconds
                away_start: float | None = last_input_at if away > 0.0 else now
            else:
                away = _free_overlap(last_input_at, now, merged_busy)
                away_start = _idle_start(last_input_at, now, merged_busy) if away > 0.0 else None
            st.away_seconds = away
            st.away_start = away_start
            if away >= break_seconds:
                st.in_break = True
                st.break_started_at = away_start
            else:
                st.in_break = False
            st.last_tick = now
            st.last_input_at = last_input_at
            return self._finish_tick(
                sample,
                local_dt,
                merged_busy,
                recall=False,
                break_started_at=None,
                unknown_gap=None,
                had_input=False,
            )

        dt = now - prev
        slept = min(sample.slept_seconds, dt)
        awake_dt = dt - slept
        awake_start = prev + slept
        had_input = (not sample.locked) and (last_input_at > prev)
        recall = False
        break_started_at: float | None = None
        unknown_gap: tuple[float, float] | None = None

        # 3. Sleep time counts as away time even during a meeting (FR-004: break after 5 min).
        if slept > 0.0:
            if st.in_break:
                st.away_seconds += slept
            else:
                if st.away_start is None:
                    st.away_start = st.last_input_at if st.last_input_at is not None else prev
                st.away_seconds += slept
                if st.away_seconds >= break_seconds:
                    recall, break_started_at = self._trigger_break(st.away_start)

        # 4. Awake gap without sleep is unknown: neither work nor break.
        if awake_dt > max_gap_seconds:
            unknown_gap = (awake_start, now)
            if st.in_break and had_input:
                st.in_break = False
                st.break_started_at = None
                st.away_seconds = 0.0
                st.away_start = None
            elif not st.in_break:
                st.away_seconds = 0.0
                st.away_start = None
            st.last_tick = now
            st.last_input_at = last_input_at
            return self._finish_tick(
                sample,
                local_dt,
                merged_busy,
                recall=recall,
                break_started_at=break_started_at,
                unknown_gap=unknown_gap,
                had_input=False,
            )

        # 5. Awake portion [awake_start, now] (FR-004, FR-005, FR-006).
        if sample.locked:
            # Locked screen counts as away time even during a meeting; break after break_minutes.
            if st.in_break:
                st.away_seconds += awake_dt
            else:
                if st.away_start is None:
                    st.away_start = awake_start
                st.away_seconds += awake_dt
                if st.away_seconds >= break_seconds:
                    r_now, brk_now = self._trigger_break(st.away_start)
                    recall = recall or r_now
                    if break_started_at is None:
                        break_started_at = brk_now
        elif had_input:
            if st.in_break:
                st.in_break = False
                st.break_started_at = None
                st.away_seconds = 0.0
                st.away_start = None
            # FR-005: time with input inside a busy span is work, and outside is active time.
            st.active_seconds += awake_dt
            trailing_free = _free_overlap(last_input_at, now, merged_busy)
            st.away_seconds = trailing_free
            st.away_start = last_input_at if trailing_free > 0.0 else None
        else:
            # Zero input in (prev, now]: busy seconds are neither work nor break (FR-005).
            free_secs = _free_overlap(awake_start, now, merged_busy)
            busy_secs = awake_dt - free_secs
            if st.in_break:
                st.away_seconds += free_secs
            else:
                if busy_secs > 0.0:
                    # A busy span breaks continuity of non-busy idle so a break cannot stitch
                    # pre-meeting idle with post-meeting idle across a meeting.
                    st.away_seconds = 0.0
                    st.away_start = None
                if free_secs > 0.0:
                    if st.away_start is None:
                        st.away_start = _free_start_for_idle(
                            last_input_at, awake_start, now, merged_busy
                        )
                    st.away_seconds += free_secs

                if st.away_seconds >= break_seconds:
                    r_now, brk_now = self._trigger_break(st.away_start or awake_start)
                    recall = recall or r_now
                    if break_started_at is None:
                        break_started_at = brk_now
                else:
                    # FR-006: non-busy idle below the 5-minute break threshold is still active time.
                    st.active_seconds += free_secs

        st.last_tick = now
        st.last_input_at = last_input_at
        return self._finish_tick(
            sample,
            local_dt,
            merged_busy,
            recall=recall,
            break_started_at=break_started_at,
            unknown_gap=unknown_gap,
            had_input=had_input,
        )

    def _finish_tick(
        self,
        sample: Sample,
        local_dt: datetime,
        merged_busy: tuple[BusySpan, ...],
        *,
        recall: bool,
        break_started_at: float | None,
        unknown_gap: tuple[float, float] | None,
        had_input: bool,
    ) -> StepResult:
        st = self._state
        cfg = self._settings
        now = sample.now

        # Paused or quiet hours (FR-006, FR-010): breaks are still noticed above, while active
        # time resets to zero and no nudges fire.
        if sample.paused or _in_quiet_hours(local_dt.hour, cfg.quiet_hours):
            if st.nudge_on_screen:
                recall = True
            self._reset_stretch()
            reason = (
                "Nudges are held while pace is paused."
                if sample.paused
                else "Nudges are held during quiet hours."
            )
            st.last_hold_reason = reason
            return StepResult(None, recall, break_started_at, reason, unknown_gap=unknown_gap)

        if st.in_break:
            st.last_hold_reason = "No nudge is pending because a break is in progress."
            return StepResult(
                None, recall, break_started_at, st.last_hold_reason, unknown_gap=unknown_gap
            )

        if sample.locked:
            st.last_hold_reason = "The next nudge is held while the Mac is locked."
            return StepResult(
                None, recall, break_started_at, st.last_hold_reason, unknown_gap=unknown_gap
            )

        if unknown_gap is not None:
            st.last_hold_reason = ""
            return StepResult(
                None, recall, break_started_at, explain(st, cfg), unknown_gap=unknown_gap
            )

        active_min = st.active_seconds / 60.0
        first_due = (not st.first_fired) and active_min >= cfg.first_nudge_minutes
        firm_due = (not st.firm_fired) and active_min >= cfg.firm_nudge_minutes

        hold_reason = _busy_hold_reason(now, merged_busy, cfg) if sample.busy is not None else ""
        if hold_reason:
            if first_due:
                st.first_delayed = True
            if firm_due:
                st.firm_delayed = True
            st.last_hold_reason = hold_reason
            return StepResult(None, recall, break_started_at, hold_reason)

        # Do not fire a new nudge on an idle minute (person may already be walking away into a
        # break, which would otherwise create a break that started before the decision).
        if not had_input:
            st.last_hold_reason = ""
            return StepResult(None, recall, break_started_at, explain(st, cfg))

        # Prefer one firm nudge if both thresholds crossed during a busy span; still allow the
        # 50-minute rule if firm nudges are capped for the day and 50-minute decisions are not.
        rule: Rule | None = None
        if firm_due and st.firm_nudges_today < cfg.max_firm_per_day:
            rule = "firm"
        elif first_due and st.first_decisions_today < cfg.max_first_per_day:
            rule = "first"
        elif firm_due:
            reason = (
                f"The next nudge is held because the daily limit of "
                f"{cfg.max_firm_per_day} firm nudges has been reached."
            )
            st.last_hold_reason = reason
            return StepResult(None, recall, break_started_at, reason)
        elif first_due:
            reason = (
                f"The next nudge is held because the daily limit of "
                f"{cfg.max_first_per_day} break decisions has been reached."
            )
            st.last_hold_reason = reason
            return StepResult(None, recall, break_started_at, reason)

        if rule is None:
            st.last_hold_reason = ""
            return StepResult(None, recall, break_started_at, explain(st, cfg))

        if rule == "first":
            delayed = st.first_delayed
            action = self._choose_first_action()
            st.first_fired = True
            st.first_delayed = False
            st.first_decisions_today += 1
        else:
            delayed = st.firm_delayed or (not st.first_fired and st.first_delayed)
            action = "send"
            st.first_fired = True
            st.firm_fired = True
            st.first_delayed = False
            st.firm_delayed = False
            st.firm_nudges_today += 1

        if action == "send":
            st.nudge_on_screen = True

        step_min = int(active_min // 10) * 10
        decision = Decision(
            at=now,
            rule=rule,
            action=action,
            delayed=delayed,
            active_step_minutes=step_min,
            breaks_today=st.breaks_today,
        )
        st.last_decision_rule = rule
        st.last_decision_at = now
        st.last_decision_action = action
        st.last_decision_delayed = delayed
        st.last_decision_active_step = step_min
        st.last_hold_reason = ""
        return StepResult(decision, recall, break_started_at, _describe_decision(decision, cfg))

    def _trigger_break(self, start: float) -> tuple[bool, float]:
        st = self._state
        recall = st.nudge_on_screen
        if self._day_of(start) == st.day:
            st.breaks_today += 1
        self._reset_stretch()
        st.in_break = True
        st.break_started_at = start
        return recall, start

    def _choose_first_action(self) -> DecisionAction:
        st = self._state
        if not self._settings.hold_back_pairs:
            return "send"
        if st.pair_next is None:
            action: DecisionAction = "send" if self._coin() else "hold_back"
            st.pair_next = "hold_back" if action == "send" else "send"
            return action
        action = st.pair_next
        st.pair_next = None
        return action

    def _day_of(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, self._tz).strftime("%Y-%m-%d")

    def _reset_stretch(self) -> None:
        st = self._state
        st.active_seconds = 0.0
        st.first_fired = False
        st.firm_fired = False
        st.first_delayed = False
        st.firm_delayed = False
        st.nudge_on_screen = False


def explain(state: State, settings: Settings) -> str:
    """One-sentence explanation of the last nudge or what holds the next one (FR-012)."""
    if state.last_hold_reason:
        return state.last_hold_reason
    if state.in_break:
        return "No nudge is pending because a break is in progress."
    if (
        state.last_decision_rule is not None
        and state.last_decision_action is not None
        and (state.nudge_on_screen or state.firm_fired)
    ):
        return _describe_last(state, settings)
    active_min = int(state.active_seconds // 60)
    if not state.first_fired:
        if state.first_decisions_today >= settings.max_first_per_day:
            return (
                f"The next nudge is held because the daily limit of "
                f"{settings.max_first_per_day} break decisions has been reached."
            )
        return (
            f"Waiting for {settings.first_nudge_minutes} minutes of active time "
            f"({active_min} minutes so far)."
        )
    if not state.firm_fired:
        if state.firm_nudges_today >= settings.max_firm_per_day:
            return (
                f"The next nudge is held because the daily limit of "
                f"{settings.max_firm_per_day} firm nudges has been reached."
            )
        return (
            f"Waiting for {settings.firm_nudge_minutes} minutes of active time "
            f"({active_min} minutes so far)."
        )
    return _describe_last(state, settings)


def _describe_decision(decision: Decision, settings: Settings) -> str:
    mins = settings.first_nudge_minutes if decision.rule == "first" else settings.firm_nudge_minutes
    kind = "break rule" if decision.rule == "first" else "firm break rule"
    suffix = " after a busy calendar span" if decision.delayed else ""
    if decision.action == "hold_back":
        return f"The {mins}-minute {kind} was held back at random{suffix}."
    return (
        f"The {mins}-minute {kind} nudged after "
        f"{decision.active_step_minutes} minutes of active time{suffix}."
    )


def _describe_last(state: State, settings: Settings) -> str:
    rule = state.last_decision_rule or "first"
    action = state.last_decision_action or "send"
    decision = Decision(
        at=state.last_decision_at or 0.0,
        rule=rule,
        action=action,
        delayed=state.last_decision_delayed,
        active_step_minutes=state.last_decision_active_step,
        breaks_today=state.breaks_today,
    )
    return _describe_decision(decision, settings)


def _in_quiet_hours(hour: int, quiet_hours: tuple[int, int] | None) -> bool:
    if quiet_hours is None:
        return False
    start_h, end_h = quiet_hours
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def _merge_spans(spans: Sequence[BusySpan]) -> tuple[BusySpan, ...]:
    if not spans:
        return ()
    ordered = sorted(spans, key=lambda s: (s.start, s.end))
    merged: list[BusySpan] = [ordered[0]]
    for sp in ordered[1:]:
        last = merged[-1]
        if sp.start <= last.end:
            merged[-1] = BusySpan(last.start, max(last.end, sp.end))
        else:
            merged.append(sp)
    return tuple(merged)


def _free_overlap(start: float, end: float, busy: Sequence[BusySpan]) -> float:
    """Seconds in ``[start, end)`` that do not overlap any span in ``busy``."""
    if end <= start:
        return 0.0
    busy_secs = 0.0
    for sp in busy:
        if sp.end <= start:
            continue
        if sp.start >= end:
            break
        busy_secs += min(end, sp.end) - max(start, sp.start)
    return max(0.0, (end - start) - busy_secs)


def _idle_start(last_input_at: float, now: float, busy: Sequence[BusySpan]) -> float:
    """Effective start of a continuous non-busy idle stretch ending at ``now``."""
    for sp in reversed(busy):
        if sp.start < now and last_input_at < sp.end <= now:
            return sp.end
    return last_input_at


def _free_start_for_idle(
    last_input_at: float,
    prev: float,
    now: float,
    busy: Sequence[BusySpan],
) -> float:
    """Start timestamp of a non-busy idle stretch first noticed in ``[prev, now)``."""
    # If any busy span overlaps [last_input_at, now) and ends before now, the non-busy idle
    # started when the last such busy span ended; otherwise it started at last_input_at (FR-004).
    latest_busy_end: float | None = None
    for sp in busy:
        if sp.end <= last_input_at:
            continue
        if sp.start >= now:
            break
        if sp.end <= now and (latest_busy_end is None or sp.end > latest_busy_end):
            latest_busy_end = sp.end
    if latest_busy_end is not None:
        return max(latest_busy_end, prev)
    return last_input_at


def _busy_hold_reason(now: float, busy: Sequence[BusySpan], settings: Settings) -> str:
    after_s = settings.after_busy_minutes * 60.0
    before_s = settings.before_busy_minutes * 60.0
    for sp in busy:
        if sp.start <= now < sp.end:
            return "The next nudge is held while a busy calendar span is running."
        if after_s > 0.0 and 0.0 <= (now - sp.end) < after_s:
            return (
                f"The next nudge is held for the {settings.after_busy_minutes}-minute "
                f"buffer after a busy span."
            )
        if before_s > 0.0 and 0.0 < (sp.start - now) <= before_s:
            return (
                f"The next nudge is held because a busy span starts within "
                f"{settings.before_busy_minutes} minutes."
            )
    return ""
