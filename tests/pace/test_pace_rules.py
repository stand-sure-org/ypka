"""Fake-clock tests for pace rules (FR-003 through FR-012, FR-014, FR-015, NFR-002)."""

from __future__ import annotations

import random
from datetime import UTC, datetime

import pytest

from ypka.pace import BusySpan, PaceRules, Sample, Settings, State, StepResult, explain

MIN = 60.0
HOUR = 3600.0


def _ts(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp()


class FakeDay:
    """Drives ``PaceRules`` minute by minute with an explicit fake clock."""

    def __init__(
        self,
        rules: PaceRules,
        start: float,
        *,
        busy: tuple[BusySpan, ...] | None = (),
    ) -> None:
        self.rules = rules
        self.now = start
        self.busy = busy
        self.last_input = start
        self.results: list[StepResult] = []
        # Prime the clock at start with fresh input.
        self.results.append(self.rules.step(Sample(now=self.now, idle_seconds=0.0, busy=self.busy)))

    def work(
        self,
        minutes: int,
        *,
        busy: tuple[BusySpan, ...] | None = ...,  # type: ignore[assignment]
        paused: bool = False,
    ) -> list[StepResult]:
        spans = self.busy if busy is ... else busy
        out: list[StepResult] = []
        for _ in range(minutes):
            self.now += MIN
            self.last_input = self.now
            res = self.rules.step(Sample(now=self.now, idle_seconds=0.0, busy=spans, paused=paused))
            self.results.append(res)
            out.append(res)
        return out

    def idle(
        self,
        minutes: int,
        *,
        busy: tuple[BusySpan, ...] | None = ...,  # type: ignore[assignment]
        locked: bool = False,
        paused: bool = False,
    ) -> list[StepResult]:
        spans = self.busy if busy is ... else busy
        out: list[StepResult] = []
        for _ in range(minutes):
            self.now += MIN
            res = self.rules.step(
                Sample(
                    now=self.now,
                    idle_seconds=self.now - self.last_input,
                    locked=locked,
                    busy=spans,
                    paused=paused,
                )
            )
            self.results.append(res)
            out.append(res)
        return out

    def sleep(
        self,
        minutes: int,
        *,
        slept_minutes: int | None = None,
        wake_with_input: bool = True,
    ) -> StepResult:
        self.now += minutes * MIN
        slept = (minutes if slept_minutes is None else slept_minutes) * MIN
        if wake_with_input:
            self.last_input = self.now - 5.0
        res = self.rules.step(
            Sample(
                now=self.now,
                idle_seconds=self.now - self.last_input,
                busy=self.busy,
                slept_seconds=slept,
            )
        )
        self.results.append(res)
        return res

    def gap(self, minutes: int, *, idle_seconds: float = 5.0) -> StepResult:
        """Advance wall clock without sleep (stalled poll / unknown gap)."""
        self.now += minutes * MIN
        self.last_input = self.now - idle_seconds
        res = self.rules.step(
            Sample(now=self.now, idle_seconds=idle_seconds, busy=self.busy, slept_seconds=0.0)
        )
        self.results.append(res)
        return res


def _decisions(results: list[StepResult]) -> list[StepResult]:
    return [r for r in results if r.decision is not None]


def test_first_nudge_at_50m_and_firm_nudge_at_90m_with_no_breaks() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))

    res_49 = day.work(49)
    assert not _decisions(res_49)
    assert "Waiting for 50 minutes" in rules.why()

    [res_50] = day.work(1)
    assert res_50.decision is not None
    assert res_50.decision.rule == "first"
    assert res_50.decision.action == "send"
    assert res_50.decision.delayed is False
    assert res_50.decision.active_step_minutes == 50
    assert res_50.decision.breaks_today == 0
    assert "50-minute break rule nudged" in res_50.why

    res_89 = day.work(39)
    assert not _decisions(res_89)

    [res_90] = day.work(1)
    assert res_90.decision is not None
    assert res_90.decision.rule == "firm"
    assert res_90.decision.action == "send"
    assert res_90.decision.active_step_minutes == 90
    assert "90-minute firm break rule nudged" in res_90.why

    # Continuing past 90m without a break does not re-fire either rule.
    assert not _decisions(day.work(30))


def test_five_minute_break_records_last_input_time_recalls_nudge_and_resets_clock() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(50)
    assert rules.state.nudge_on_screen is True

    last_in = day.last_input
    # 4 idle minutes is not yet a break (no recall, no break_started_at).
    r4 = day.idle(4)
    assert all(not r.recall and r.break_started_at is None for r in r4)
    assert rules.state.breaks_today == 0

    # Minute 5 confirms the break starting at last_input (not the minute it was noticed).
    [r5] = day.idle(1)
    assert r5.break_started_at == pytest.approx(last_in)
    assert r5.recall is True
    assert rules.state.in_break is True
    assert rules.state.breaks_today == 1
    assert rules.state.active_seconds == 0.0
    assert rules.state.nudge_on_screen is False

    # Staying idle does not recall again or double-count the break.
    r_more = day.idle(5)
    assert all(not r.recall and r.break_started_at is None for r in r_more)
    assert rules.state.breaks_today == 1

    # Returning to work needs a fresh 50 minutes.
    assert not _decisions(day.work(49))
    [again] = day.work(1)
    assert again.decision is not None
    assert again.decision.rule == "first"
    assert again.decision.breaks_today == 1


def test_brief_idle_under_5m_does_not_nudge_empty_chair_and_counts_on_return() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(48)

    # User stops typing for 3 minutes: no nudge fires while idle (could be walking away).
    idle_res = day.idle(3)
    assert not _decisions(idle_res)

    # User returns at minute 51 (total active time includes the 3-min reading pause per FR-006).
    [ret] = day.work(1)
    assert ret.decision is not None
    assert ret.decision.rule == "first"
    assert ret.decision.active_step_minutes == 50


def test_locked_screen_and_sleep_require_five_minutes_even_during_meeting() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(49)

    # Locking for 1 minute is NOT a break (FR-004): active time stays at 49m, no break counted.
    busy_now = (BusySpan(day.now, day.now + 30 * MIN),)
    [brief_lock] = day.idle(1, busy=busy_now, locked=True)
    assert brief_lock.break_started_at is None
    assert brief_lock.decision is None
    assert rules.state.breaks_today == 0
    assert rules.state.active_seconds == pytest.approx(49 * MIN)

    # Returning to work outside busy reaches 50m and fires the first nudge.
    [nudge_res] = day.work(1, busy=())
    assert nudge_res.decision is not None
    assert nudge_res.decision.rule == "first"
    assert rules.state.nudge_on_screen is True

    # Locking for 5 full minutes during a busy span counts as a break and recalls the nudge.
    lock_start = day.now
    busy_later = (BusySpan(day.now, day.now + 30 * MIN),)
    lock_4 = day.idle(4, busy=busy_later, locked=True)
    assert all(r.break_started_at is None and not r.recall for r in lock_4)
    [lock_5] = day.idle(1, busy=busy_later, locked=True)
    assert lock_5.break_started_at == pytest.approx(lock_start)
    assert lock_5.recall is True
    assert rules.state.breaks_today == 1

    # Work another 50m, then close laptop lid for 20 min of measured sleep and wake with input.
    day.work(50)
    assert rules.state.nudge_on_screen is True
    pre_sleep_input = day.last_input
    wake_res = day.sleep(20, wake_with_input=True)
    assert wake_res.break_started_at == pytest.approx(pre_sleep_input)
    assert wake_res.recall is True
    assert rules.state.breaks_today == 2
    assert rules.state.in_break is False
    assert rules.state.active_seconds == 0.0

    # Short measured sleep (< 5 min) does not invent a break.
    day.work(20)
    short_sleep = day.sleep(3, slept_minutes=2, wake_with_input=True)
    assert short_sleep.break_started_at is None
    assert rules.state.breaks_today == 2


def test_awake_gap_without_sleep_is_unknown_neither_work_nor_break() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(45)
    pre_gap = day.now

    # 16-minute stalled poll while awake (slept_seconds=0), last input 5s ago (FR-018).
    res = day.gap(16, idle_seconds=5.0)
    assert res.break_started_at is None
    assert res.decision is None
    assert res.unknown_gap == (pre_gap, day.now)
    assert rules.state.breaks_today == 0
    assert rules.state.in_break is False
    assert rules.state.active_seconds == pytest.approx(45 * MIN)

    # Continuing 5 minutes of work reaches 50m and nudges normally.
    decs = _decisions(day.work(5))
    assert len(decs) == 1
    assert decs[0].decision is not None
    assert decs[0].decision.rule == "first"


def test_breaks_are_still_noticed_during_quiet_hours_and_pause() -> None:
    # Decision at 21:51, person stops typing at 21:58, quiet hours start at 22:00 (FR-004, FR-010).
    rules = PaceRules(Settings(quiet_hours=(22, 7)), tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 21, 1))
    [r50] = day.work(50)[-1:]
    assert r50.decision is not None
    assert r50.decision.rule == "first"

    day.work(7)  # 21:58
    stopped_at = day.last_input
    # Idle 2m until 22:00 (quiet hours begins and recalls nudge, resets active time), then 3m more.
    idle_before_22 = day.idle(2)
    assert idle_before_22[-1].recall is True
    assert rules.state.active_seconds == 0.0
    assert "quiet hours" in idle_before_22[-1].why

    idle_in_quiet = day.idle(3)  # 22:03 -> 5m since 21:58
    assert idle_in_quiet[-1].break_started_at == pytest.approx(stopped_at)
    assert rules.state.breaks_today == 1
    assert not _decisions(idle_in_quiet)

    # Same while paused: pause at 10:01 after decision, walk away -> break still reported at 10:06.
    rules_p = PaceRules(tz=UTC)
    day_p = FakeDay(rules_p, _ts(2026, 6, 15, 9, 10))
    day_p.work(50)  # 10:00 nudge
    paused_at = day_p.last_input
    paused_idle = day_p.idle(5, paused=True)
    assert paused_idle[0].recall is True
    assert rules_p.state.active_seconds == 0.0
    assert paused_idle[-1].break_started_at == pytest.approx(paused_at)
    assert rules_p.state.breaks_today == 1


def test_break_minutes_one_nudges_on_steady_work_and_detects_one_minute_break() -> None:
    rules = PaceRules(Settings(break_minutes=1, quiet_hours=None), tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))

    # 60 minutes of steady work (1-min polls with fresh input) must NOT invent breaks.
    res_60 = day.work(60)
    assert rules.state.breaks_today == 0
    decs = _decisions(res_60)
    assert len(decs) == 1
    assert decs[0].decision is not None
    assert decs[0].decision.rule == "first"

    # Stopping input for 1 full minute now triggers a 1-minute break and recalls the nudge.
    stopped_at = day.last_input
    [brk] = day.idle(1)
    assert brk.break_started_at == pytest.approx(stopped_at)
    assert brk.recall is True
    assert rules.state.breaks_today == 1


def test_backward_clock_step_is_unknown_gap_and_recovers() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(49)
    prev = day.now

    # NTP steps clock back by 3 seconds (FR-018): unknown gap, no ValueError, no lost work.
    stepped_back = prev - 3.0
    back_res = rules.step(Sample(now=stepped_back, idle_seconds=0.0, busy=()))
    assert back_res.unknown_gap == (stepped_back, prev)
    assert back_res.decision is None
    assert back_res.break_started_at is None
    assert rules.state.active_seconds == pytest.approx(49 * MIN)
    assert rules.state.breaks_today == 0

    # Next normal minute recovers cleanly and fires the 50m nudge.
    next_res = rules.step(Sample(now=stepped_back + MIN, idle_seconds=0.0, busy=()))
    assert next_res.unknown_gap is None
    assert next_res.decision is not None
    assert next_res.decision.rule == "first"


def test_idle_inside_busy_span_is_neither_work_nor_break_and_does_not_stitch_breaks() -> None:
    meeting = BusySpan(_ts(2026, 6, 15, 9, 40), _ts(2026, 6, 15, 10, 10))
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=(meeting,))

    # Work 38 min, then 2 min idle before meeting starts at 9:40.
    day.work(38)
    day.idle(2)
    assert rules.state.active_seconds == pytest.approx(40 * MIN)

    # Sit idle for the entire 30-min meeting: neither work nor break (FR-005).
    meet_res = day.idle(30)
    assert all(r.break_started_at is None for r in meet_res)
    assert rules.state.in_break is False
    assert rules.state.breaks_today == 0
    assert rules.state.active_seconds == pytest.approx(40 * MIN)

    # 3 idle minutes after meeting must NOT stitch with the 2 pre-meeting minutes into a break.
    post_3 = day.idle(3)
    assert all(r.break_started_at is None for r in post_3)
    assert rules.state.breaks_today == 0

    # Two more continuous idle minutes (5 non-busy minutes since 10:10) confirm a break at 10:10.
    post_2 = day.idle(2)
    assert post_2[-1].break_started_at == pytest.approx(meeting.end)
    assert rules.state.breaks_today == 1


def test_input_inside_busy_span_is_work_and_holds_nudge_until_5m_after_meeting() -> None:
    meeting = BusySpan(_ts(2026, 6, 15, 9, 40), _ts(2026, 6, 15, 10, 10))
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=(meeting,))

    # Work continuously from 9:00 through the meeting (9:40..10:10) until 10:14: held by busy + 5m.
    res_until_1014 = day.work(74)
    assert not _decisions(res_until_1014)
    assert "5-minute buffer" in res_until_1014[-1].why

    # At 10:15 (exactly 5m after meeting end), delayed 50-minute nudge fires with delayed=True.
    [res_1015] = day.work(1)
    assert res_1015.decision is not None
    assert res_1015.decision.rule == "first"
    assert res_1015.decision.delayed is True
    assert res_1015.decision.active_step_minutes == 70
    assert "after a busy calendar span" in res_1015.why


def test_nudge_held_when_busy_span_starts_within_15_minutes() -> None:
    meeting = BusySpan(_ts(2026, 6, 15, 10, 0), _ts(2026, 6, 15, 10, 30))
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=(meeting,))

    # At 9:50 (10 min before meeting): held because meeting starts within 15 minutes (FR-008).
    res_50 = day.work(50)
    assert not _decisions(res_50)
    assert "within 15 minutes" in res_50[-1].why

    # Also test exact 15-minute boundary: 9:45 before 10:00 meeting holds.
    rules_edge = PaceRules(Settings(first_nudge_minutes=45), tz=UTC)
    day_edge = FakeDay(rules_edge, _ts(2026, 6, 15, 9, 0), busy=(meeting,))
    edge_res = day_edge.work(45)
    assert not _decisions(edge_res)
    assert "within 15 minutes" in edge_res[-1].why


def test_crossing_both_50m_and_90m_during_busy_span_emits_one_firm_nudge() -> None:
    meeting = BusySpan(_ts(2026, 6, 15, 9, 40), _ts(2026, 6, 15, 10, 40))
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=(meeting,))

    # Work through entire 60-min meeting + 4m buffer = 104 min active: held.
    assert not _decisions(day.work(104))

    # At 10:45 (5m after meeting): fires ONE firm nudge, not first + firm back-to-back.
    [res] = day.work(1)
    assert res.decision is not None
    assert res.decision.rule == "firm"
    assert res.decision.delayed is True
    assert res.decision.active_step_minutes == 100
    assert not _decisions(day.work(10))


def test_daily_caps_count_held_back_first_decisions_and_keep_firm_separate() -> None:
    rng = random.Random(123)  # noqa: S311 - deterministic fake-clock test
    settings = Settings(
        max_first_per_day=6,
        max_firm_per_day=3,
        quiet_hours=None,
        hold_back_pairs=True,
    )
    rules = PaceRules(settings, tz=UTC, coin=lambda: rng.randrange(2) == 0)
    day = FakeDay(rules, _ts(2026, 6, 15, 8, 0))

    first_actions: list[str] = []
    for _ in range(7):
        res = day.work(50)
        decs = _decisions(res)
        if decs:
            first_actions.append(decs[0].decision.action)  # type: ignore[union-attr]
        day.idle(5)

    # Exactly 6 first decisions fired (7th capped), with exact 1-in-2 pairing on all 3 pairs.
    assert len(first_actions) == 6
    assert rules.state.first_decisions_today == 6
    for i in (0, 2, 4):
        assert set(first_actions[i : i + 2]) == {"send", "hold_back"}

    # Even with first cap full (6/6), 90-minute firm nudges still fire up to 3/day.
    firm_count = 0
    for _ in range(4):
        res = day.work(90)
        decs = _decisions(res)
        firm_count += sum(1 for r in decs if r.decision and r.decision.rule == "firm")
        day.idle(5)
    assert firm_count == 3
    assert rules.state.firm_nudges_today == 3


def test_held_back_50m_still_triggers_90m_firm_nudge_and_does_not_recall() -> None:
    # Coin always returns False -> first decision of pair is held_back.
    rules = PaceRules(Settings(hold_back_pairs=True), tz=UTC, coin=lambda: False)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))

    [r50] = day.work(50)[-1:]
    assert r50.decision is not None
    assert r50.decision.rule == "first"
    assert r50.decision.action == "hold_back"
    assert rules.state.nudge_on_screen is False

    # Taking a break after a held-back decision does not emit recall=True.
    break_res = day.idle(5)
    assert break_res[-1].break_started_at is not None
    assert all(not r.recall for r in break_res)

    # Now ignore a held-back 50m decision -> 90m firm nudge STILL fires as "send" (FR-007).
    rules2 = PaceRules(Settings(hold_back_pairs=True), tz=UTC, coin=lambda: False)
    day2 = FakeDay(rules2, _ts(2026, 6, 15, 9, 0))
    d1 = _decisions(day2.work(50))
    assert len(d1) == 1
    assert d1[0].decision is not None
    assert d1[0].decision.action == "hold_back"
    d2 = _decisions(day2.work(40))
    assert len(d2) == 1
    assert d2[0].decision is not None
    assert d2[0].decision.rule == "firm"
    assert d2[0].decision.action == "send"


def test_mark_send_failed_clears_on_screen_without_refunding_cap() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(50)
    assert rules.state.first_decisions_today == 1
    assert rules.state.nudge_on_screen is True

    rules.mark_send_failed()
    assert rules.state.nudge_on_screen is False
    assert rules.state.first_decisions_today == 1
    # Subsequent break does not ask to recall a failed nudge.
    assert all(not r.recall for r in day.idle(5))


def test_pause_quiet_hours_and_midnight_reset() -> None:
    rules = PaceRules(
        Settings(quiet_hours=(22, 7), hold_back_pairs=True), tz=UTC, coin=lambda: True
    )
    day = FakeDay(rules, _ts(2026, 6, 15, 21, 0))

    # Fire 1st half of pair at 21:50 (nudge on screen).
    [r50] = day.work(50)[-1:]
    assert r50.decision is not None
    assert rules.state.pair_next == "hold_back"
    assert rules.state.nudge_on_screen is True

    # Pause recalls on-screen nudge and resets active time to zero (FR-006, FR-010).
    [p_res] = day.work(1, paused=True)
    assert p_res.recall is True
    assert rules.state.active_seconds == 0.0
    assert "paused" in p_res.why

    # Quiet hours at 22:00 suppress nudges and keep active time at zero.
    day.work(8)
    assert not _decisions(day.work(60))
    assert rules.state.active_seconds == 0.0
    assert "quiet hours" in rules.why()

    # Overnight sleep to 08:00 next day resets caps, breaks_today (not counting overnight sleep),
    # and pair_next (unpaired decision from day 1 does not leak into day 2).
    wake = day.sleep(9 * 60)
    assert wake.break_started_at is None or rules.state.breaks_today == 0
    assert rules.state.day == "2026-06-16"
    assert rules.state.first_decisions_today == 0
    assert rules.state.pair_next is None
    assert rules.state.breaks_today == 0


def test_no_calendar_works_from_input_alone_and_reports_calendar_unavailable() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=None)
    assert rules.state.calendar_available is False
    decs = _decisions(day.work(50, busy=None))
    assert len(decs) == 1
    assert decs[0].decision is not None
    assert decs[0].decision.rule == "first"


def test_custom_settings_and_state_roundtrip_match_uninterrupted_run() -> None:
    cfg = Settings(
        break_minutes=3,
        first_nudge_minutes=20,
        firm_nudge_minutes=35,
        after_busy_minutes=2,
        before_busy_minutes=5,
        max_first_per_day=2,
        max_firm_per_day=1,
        quiet_hours=(12, 13),
        hold_back_pairs=True,
    )
    r_cont = PaceRules(cfg, tz=UTC, coin=lambda: True)
    r_split = PaceRules(cfg, tz=UTC, coin=lambda: True)

    t = _ts(2026, 6, 15, 9, 0)
    samples = [Sample(now=t + i * MIN, idle_seconds=0.0, busy=()) for i in range(40)]

    out_cont = [r_cont.step(s) for s in samples]
    out_first = [r_split.step(s) for s in samples[:15]]
    reloaded = State.from_dict(r_split.state.to_dict())
    r_resumed = PaceRules(cfg, state=reloaded, tz=UTC, coin=lambda: True)
    out_second = [r_resumed.step(s) for s in samples[15:]]

    assert out_cont == out_first + out_second
    assert r_cont.state == r_resumed.state


def test_why_is_always_one_sentence_and_settings_validate() -> None:
    rules = PaceRules(tz=UTC)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0))
    day.work(55)
    day.idle(5)
    for r in day.results:
        assert r.why
        assert "\n" not in r.why
        assert r.why.endswith(".")
    assert explain(rules.state, rules.settings).endswith(".")

    with pytest.raises(ValueError, match="firm_nudge_minutes"):
        Settings(first_nudge_minutes=50, firm_nudge_minutes=50)
    with pytest.raises(ValueError, match="quiet_hours"):
        Settings(quiet_hours=(9, 9))
    with pytest.raises(ValueError, match="max_gap_minutes"):
        Settings(max_gap_minutes=0)
    with pytest.raises(ValueError, match="slept_seconds"):
        Sample(now=day.now, idle_seconds=0.0, slept_seconds=-1.0)
    with pytest.raises(ValueError, match="active_seconds"):
        State.from_dict({"active_seconds": float("nan")})
    with pytest.raises(ValueError, match="away_seconds"):
        State.from_dict({"away_seconds": -5.0})


def test_cold_start_idle_outside_vs_inside_meeting_and_duplicate_tick() -> None:
    t0 = _ts(2026, 6, 15, 9, 0)
    # Starting 6 min idle outside any meeting starts in_break without incrementing breaks.
    r_idle = PaceRules(tz=UTC)
    r_idle.step(Sample(now=t0, idle_seconds=6 * MIN, busy=()))
    assert r_idle.state.in_break is True
    assert r_idle.state.break_started_at == pytest.approx(t0 - 6 * MIN)
    assert r_idle.state.breaks_today == 0

    # Starting 10 minutes idle inside a running meeting is NOT a break (FR-005).
    meeting = BusySpan(t0 - 15 * MIN, t0 + 15 * MIN)
    r_meet = PaceRules(tz=UTC)
    r_meet.step(Sample(now=t0, idle_seconds=10 * MIN, busy=(meeting,)))
    assert r_meet.state.in_break is False

    # Same-timestamp repeat tick adds zero elapsed active time.
    r_dup = PaceRules(tz=UTC)
    r_dup.step(Sample(now=t0, idle_seconds=0.0, busy=()))
    r_dup.step(Sample(now=t0, idle_seconds=0.0, busy=()))
    assert r_dup.state.active_seconds == 0.0


def test_realistic_invented_workday_end_to_end() -> None:
    # Deterministic pair sequence: first pair sends then holds; second pair holds then sends.
    flips = iter([True, False, True])
    cfg = Settings(hold_back_pairs=True, quiet_hours=(22, 7))
    rules = PaceRules(cfg, tz=UTC, coin=lambda: next(flips))

    meeting_am = BusySpan(_ts(2026, 6, 15, 10, 0), _ts(2026, 6, 15, 10, 30))
    meeting_pm = BusySpan(_ts(2026, 6, 15, 14, 0), _ts(2026, 6, 15, 14, 30))
    busy = (meeting_am, meeting_pm)
    day = FakeDay(rules, _ts(2026, 6, 15, 9, 0), busy=busy)

    # 9:00-9:45: 45m active (held at 9:45 if due, not due yet).
    assert not _decisions(day.work(45))
    # 9:45-10:00: reaches 50m at 9:50, held because meeting_am starts within 15 min!
    assert not _decisions(day.work(15))
    # 10:00-10:30: watches meeting_am passively (no input -> neither work nor break).
    assert not _decisions(day.idle(30))
    # 10:30-10:34: types 4m after meeting (5-min buffer holds).
    assert not _decisions(day.work(4))
    # 10:35: 5-min buffer ends -> delayed 50m decision #1 fires ("send").
    [d1] = day.work(1)
    assert d1.decision is not None
    assert d1.decision.rule == "first"
    assert d1.decision.action == "send"
    assert d1.decision.delayed is True

    # 10:35-10:40: takes a 5-min break -> recalls nudge, resets clock.
    brk = day.idle(5)
    assert brk[-1].recall is True
    assert brk[-1].break_started_at is not None

    # 10:40-11:30: 50m active -> 2nd half of pair #1 ("hold_back").
    [d2] = _decisions(day.work(50))
    assert d2.decision is not None
    assert d2.decision.rule == "first"
    assert d2.decision.action == "hold_back"

    # 11:30-12:10: keeps working another 40m -> 90m firm nudge fires ("send").
    [d3] = _decisions(day.work(40))
    assert d3.decision is not None
    assert d3.decision.rule == "firm"
    assert d3.decision.action == "send"

    # 12:10-12:55: closes laptop for 45-min lunch sleep -> recalls firm nudge, resets clock.
    lunch = day.sleep(45, wake_with_input=True)
    assert lunch.recall is True
    assert lunch.break_started_at is not None

    assert rules.state.first_decisions_today == 2
    assert rules.state.firm_nudges_today == 1
    assert rules.state.breaks_today == 2
