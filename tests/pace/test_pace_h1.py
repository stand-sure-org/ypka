"""Tests for H1 statistical evaluator on invented data (NFR-001, NFR-002, NFR-004, D9)."""

from __future__ import annotations

import dataclasses
import math
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ypka.pace import (
    DecisionStatus,
    H1AlreadyScored,
    H1NotReady,
    PaceConfig,
    PaceRules,
    PaceStore,
    PublicH1Summary,
    Sample,
    Settings,
    StoredDecision,
    any_annoyance_stop,
    check_first_week_feasibility,
    classify_outcome,
    evaluate_h1,
    evaluate_store,
    fisher_exact_two_sided,
    format_local_h1,
    format_public_h1,
    h1_progress,
    load_config,
    save_config,
    score_h1_once,
    store_progress,
)

DAY_S = 86_400.0
MIN_S = 60.0
BASE_DT = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)


def _dec(
    t: float,
    *,
    rule: str = "first",
    status: DecisionStatus = "sent",
    next_break: float | None = None,
    unknown: bool = False,
) -> StoredDecision:
    return StoredDecision(
        time=t,
        rule=rule,  # type: ignore[arg-type]
        status=status,
        delayed=False,
        active_step=50 if rule == "first" else 90,
        breaks_today=0,
        next_break=next_break,
        next_break_unknown=unknown,
    )


def _make_paired_study(
    *,
    days: int,
    per_day: int,
    p_sent: float,
    p_held: float,
    seed: int = 42,
    day_sd: float = 0.0,
    failed_rate: float = 0.0,
    unknown_sent_rate: float = 0.0,
    unknown_held_rate: float = 0.0,
) -> list[StoredDecision]:
    """Generate synthetic paired within-day 50-minute decisions (NFR-002)."""
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic study
    out: list[StoredDecision] = []
    for day_idx in range(days):
        day_shift = rng.gauss(0.0, day_sd) if day_sd > 0.0 else 0.0
        ps = min(1.0, max(0.0, p_sent + day_shift))
        ph = min(1.0, max(0.0, p_held + day_shift))
        day_start = (BASE_DT + timedelta(days=day_idx)).timestamp()

        pair_next: DecisionStatus | None = None
        for slot in range(per_day):
            t = day_start + slot * 3600.0
            if pair_next is None:
                arm: DecisionStatus = "sent" if rng.randrange(2) == 0 else "held back"
                pair_next = "held back" if arm == "sent" else "sent"
            else:
                arm = pair_next
                pair_next = None

            if arm == "sent":
                status: DecisionStatus = "failed" if rng.random() < failed_rate else "sent"
                if rng.random() < unknown_sent_rate:
                    out.append(_dec(t, status=status, unknown=True))
                else:
                    took = rng.random() < ps
                    nb = t + 180.0 if took else t + 1800.0
                    out.append(_dec(t, status=status, next_break=nb))
            else:
                if rng.random() < unknown_held_rate:
                    out.append(_dec(t, status="held back", unknown=True))
                else:
                    took = rng.random() < ph
                    nb = t + 180.0 if took else None
                    out.append(_dec(t, status="held back", next_break=nb))
    return out


def test_classify_outcome_covers_instant_obedience_boundaries_pending_and_unknown() -> None:
    t0 = BASE_DT.timestamp()
    # Instant obedience: last input 25s before nudge, break completed after nudge (NFR-001).
    assert classify_outcome(_dec(t0, next_break=t0 - 25.0), now=t0 + 600.0) == "break"
    # Break at exact 10-minute boundary counts; 10m + 1s does not.
    assert classify_outcome(_dec(t0, next_break=t0 + 10 * MIN_S), now=t0 + 20 * MIN_S) == "break"
    assert (
        classify_outcome(_dec(t0, next_break=t0 + 10 * MIN_S + 1.0), now=t0 + 20 * MIN_S)
        == "no_break"
    )
    # Unknown gap is always unknown.
    assert classify_outcome(_dec(t0, unknown=True), now=t0 + 30 * MIN_S) == "unknown"
    # Unsettled (< 15m) with no break yet is pending; at 15m it settles to no_break.
    assert classify_outcome(_dec(t0), now=t0 + 15 * MIN_S - 1.0) == "pending"
    assert classify_outcome(_dec(t0), now=t0 + 15 * MIN_S) == "no_break"


def test_fisher_exact_two_sided_matches_known_values() -> None:
    assert fisher_exact_two_sided(0, 90, 0, 90) == pytest.approx(1.0)
    assert fisher_exact_two_sided(2, 88, 1, 89) == pytest.approx(1.0)
    # 8 vs 0 out of 90 each: 2 * C(90, 8) / C(180, 8)
    expected = 2.0 * math.comb(90, 8) / math.comb(180, 8)
    assert fisher_exact_two_sided(8, 82, 0, 90) == pytest.approx(expected)
    assert fisher_exact_two_sided(8, 82, 0, 90) < 0.01


def test_h1_shown_with_25pp_lift_and_itt_failed_and_firm_ignored() -> None:
    decisions = _make_paired_study(
        days=36, per_day=5, p_sent=0.65, p_held=0.35, failed_rate=0.10, seed=7
    )
    # Add 90-minute firm nudges that must be completely ignored by H1.
    for i in range(20):
        t = BASE_DT.timestamp() + i * DAY_S + 5400.0
        decisions.append(_dec(t, rule="firm", status="sent", next_break=t + 60.0))

    now = BASE_DT.timestamp() + 40 * DAY_S
    report = evaluate_h1(decisions, now=now, tz=UTC, n_resamples=2000, seed=101)
    assert report.trusted is True
    assert report.public.outcome == "shown"
    assert report.public.ci_low_points > 0.0
    assert report.public.lift_points > 15.0
    assert report.public.stopped_by_nfr004 is False
    assert report.firm_ignored == 20
    assert report.sent_failed > 0
    assert report.sent_known + report.held_known == 180
    assert report.pairing_imbalanced_days == 0


def test_h1_refuted_when_entire_ci_below_10_points() -> None:
    # Zero true lift across 40 days x 5 decisions = 200 decisions.
    decisions = _make_paired_study(days=40, per_day=5, p_sent=0.40, p_held=0.40, seed=11)
    # Make exact equal break rates per day so CI is tightly centered near 0 (< 10pp).
    exact: list[StoredDecision] = []
    for day_idx in range(36):
        t0 = BASE_DT.timestamp() + day_idx * DAY_S
        # 6 decisions per day: 3 sent (1 break), 3 held back (1 break) -> 0pp lift every day.
        for slot, (status, broke) in enumerate(
            [
                ("sent", True),
                ("held back", True),
                ("sent", False),
                ("held back", False),
                ("sent", False),
                ("held back", False),
            ]
        ):
            t = t0 + slot * 3600.0
            exact.append(_dec(t, status=status, next_break=t + 120.0 if broke else None))

    report = evaluate_h1(exact, now=BASE_DT.timestamp() + 40 * DAY_S, tz=UTC, n_resamples=1000)
    assert report.public.outcome == "refuted"
    assert report.public.lift_points == pytest.approx(0.0)
    assert report.public.ci_high_points < 10.0
    assert len(decisions) == 200


def test_h1_shown_takes_precedence_when_ci_is_strictly_positive_below_10_points() -> None:
    # Every day has +5pp lift (e.g., 10/20 vs 9/20 across days): CI is strictly > 0 and < 10.
    decisions: list[StoredDecision] = []
    for day_idx in range(36):
        t0 = BASE_DT.timestamp() + day_idx * DAY_S
        # 5 decisions/day: 3 sent, 2 held; alternate to keep overall 60% vs 55% with tiny variance.
        for slot in range(6):
            t = t0 + slot * 3600.0
            if slot % 2 == 0:
                broke = (day_idx * 3 + slot // 2) % 20 < 12  # 60%
                decisions.append(_dec(t, status="sent", next_break=t + 60.0 if broke else None))
            else:
                broke = (day_idx * 3 + slot // 2) % 20 < 11  # 55%
                decisions.append(
                    _dec(t, status="held back", next_break=t + 60.0 if broke else None)
                )

    report = evaluate_h1(decisions, now=BASE_DT.timestamp() + 40 * DAY_S, tz=UTC, n_resamples=2000)
    assert report.public.ci_low_points > 0.0
    assert report.public.ci_high_points < 10.0
    assert report.public.outcome == "shown"


def test_h1_not_shown_when_ci_straddles_zero_and_reaches_above_10_points() -> None:
    # Small sample reaching 12-week horizon with noisy +4pp lift: CI spans negative to > +10pp.
    decisions: list[StoredDecision] = []
    for day_idx in range(12):
        # Spread across 12 weeks (every 8 days -> 88 days > 84-day horizon).
        t0 = BASE_DT.timestamp() + day_idx * 8 * DAY_S
        s_broke = day_idx < 7  # 7/12 = 58.3%
        h_broke = day_idx < 6  # 6/12 = 50.0%
        decisions.append(_dec(t0, status="sent", next_break=t0 + 60.0 if s_broke else None))
        decisions.append(
            _dec(t0 + 3600.0, status="held back", next_break=t0 + 3660.0 if h_broke else None)
        )

    report = evaluate_h1(decisions, now=BASE_DT.timestamp() + 90 * DAY_S, tz=UTC, n_resamples=2000)
    assert report.public.ci_low_points <= 0.0
    assert report.public.ci_high_points >= 10.0
    assert report.public.outcome == "not shown"


def test_unpaired_last_decision_of_odd_day_is_kept_in_overall_share() -> None:
    # 60 days x 3 decisions/day = 180 decisions (odd per day -> every day has an unpaired 3rd).
    decisions: list[StoredDecision] = []
    for day_idx in range(60):
        t0 = BASE_DT.timestamp() + day_idx * DAY_S
        # Pair: 1 sent (breaks), 1 held back (no break).
        decisions.append(_dec(t0, status="sent", next_break=t0 + 60.0))
        decisions.append(_dec(t0 + 3600.0, status="held back", next_break=None))
        # Unpaired 3rd alternates arm across days, never breaks:
        # sent 60/90 (66.7%), held 0/90 (0%) -> +66.7pp (not +100pp).
        extra_arm: DecisionStatus = "sent" if day_idx % 2 == 0 else "held back"
        decisions.append(_dec(t0 + 7200.0, status=extra_arm, next_break=None))

    report = evaluate_h1(decisions, now=BASE_DT.timestamp() + 65 * DAY_S, tz=UTC, n_resamples=1000)
    assert report.sent_known == 90
    assert report.held_known == 90
    assert report.public.lift_points == pytest.approx(100.0 * (60 / 90 - 0 / 90))


def test_readiness_guard_prevents_early_peeking_and_h1_progress_hides_outcomes() -> None:
    decisions = _make_paired_study(days=10, per_day=4, p_sent=0.80, p_held=0.20, seed=5)
    now = BASE_DT.timestamp() + 12 * DAY_S

    prog = h1_progress(decisions, now=now, tz=UTC)
    assert prog.ready is False
    assert prog.settled_known == 40
    assert prog.days_observed == 10
    # H1Progress has no outcome/break/lift fields (cannot peek).
    field_names = {f.name for f in dataclasses.fields(prog)}
    assert not (field_names & {"lift_points", "sent_breaks", "held_breaks", "outcome"})

    with pytest.raises(H1NotReady):
        evaluate_h1(decisions, now=now, tz=UTC)

    # At 12 weeks (84 days elapsed), scoring becomes ready even with fewer than 180 decisions.
    prog_12w = h1_progress(decisions, now=BASE_DT.timestamp() + 85 * DAY_S, tz=UTC)
    assert prog_12w.ready is True


def test_first_week_feasibility_check() -> None:
    start = BASE_DT.timestamp()
    low = [_dec(start + i * 10_000.0, status="sent") for i in range(14)]
    low_check = check_first_week_feasibility(low, start=start, now=start + 7 * DAY_S)
    assert low_check.complete_week is True
    assert low_check.decisions_in_week == 14
    assert low_check.projected_12_weeks == 168
    assert low_check.feasible is False

    enough = [_dec(start + i * 10_000.0, status="sent") for i in range(15)]
    ok_check = check_first_week_feasibility(enough, start=start, now=start + 7 * DAY_S)
    assert ok_check.feasible is True
    assert ok_check.projected_12_weeks == 180


def test_differential_unknown_outcomes_marks_untrusted_and_blocks_shown() -> None:
    # Strong naive lift, but 15 unknown outcomes on sent vs 0 on held back (e.g., turning off).
    decisions = _make_paired_study(days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=9)
    for i in range(15):
        t = BASE_DT.timestamp() + i * DAY_S + 20_000.0
        decisions.append(_dec(t, status="sent", unknown=True))

    report = evaluate_h1(decisions, now=BASE_DT.timestamp() + 40 * DAY_S, tz=UTC, n_resamples=1000)
    assert report.raw_outcome == "shown"
    assert report.trusted is False
    assert report.unknown_balance_p < 0.05
    assert report.public.outcome == "not shown"
    assert any("not trusted" in w for w in report.warnings)


def test_any_annoyance_stop_checks_every_rolling_7_day_window() -> None:
    assert any_annoyance_stop([]) is False
    # 3 pause days spanning 8 calendar days (Jun 1, Jun 4, Jun 8): no 7-day window has 3.
    assert any_annoyance_stop(["2026-06-01", "2026-06-04", "2026-06-08"]) is False
    # 3 pause days within 7 inclusive days (Jun 1..Jun 7): triggered.
    assert any_annoyance_stop(["2026-06-01", "2026-06-04", "2026-06-07"]) is True
    # Triggered early in the study still counts weeks later.
    early = [("2026-06-01", "paused"), ("2026-06-02", "off"), ("2026-06-03", "paused")]
    assert any_annoyance_stop(early) is True


def test_cluster_bootstrap_reflects_day_correlation() -> None:
    # Two studies with identical marginal rates (50% sent, 50% held):
    # (A) zero day-level variance (every day 3/6 vs 3/6) vs
    # (B) strong day-level alternating lift (+100% half the days, -100% other half).
    tight: list[StoredDecision] = []
    clustered: list[StoredDecision] = []
    for day_idx in range(36):
        t0 = BASE_DT.timestamp() + day_idx * DAY_S
        for slot in range(6):
            t = t0 + slot * 3600.0
            arm: DecisionStatus = "sent" if slot % 2 == 0 else "held back"
            broke_tight = slot < 2  # 1/3 sent, 1/3 held every day -> 0pp every day
            tight.append(_dec(t, status=arm, next_break=t + 60.0 if broke_tight else None))
            broke_cl = (arm == "sent") if day_idx % 2 == 0 else (arm == "held back")
            clustered.append(_dec(t, status=arm, next_break=t + 60.0 if broke_cl else None))

    now = BASE_DT.timestamp() + 40 * DAY_S
    r_tight = evaluate_h1(tight, now=now, tz=UTC, n_resamples=1000, seed=1)
    r_cl = evaluate_h1(clustered, now=now, tz=UTC, n_resamples=1000, seed=1)
    width_tight = r_tight.public.ci_high_points - r_tight.public.ci_low_points
    width_cl = r_cl.public.ci_high_points - r_cl.public.ci_low_points
    assert width_tight == pytest.approx(0.0)
    assert width_cl > 40.0


def test_since_excludes_p5_trial_week_and_pairing_warning_flags_unfiltered_mix() -> None:
    p5_start = BASE_DT.timestamp()
    h1_start = p5_start + 7 * DAY_S
    # 7 days of P5 trial (hold_back_pairs=False -> 4 sent/day, 0 held back/day).
    p5_rows = [
        _dec(p5_start + d * DAY_S + s * 3600.0, status="sent", next_break=None)
        for d in range(7)
        for s in range(4)
    ]
    h1_rows = [
        StoredDecision(
            time=d.time + 7 * DAY_S,
            rule=d.rule,
            status=d.status,
            delayed=d.delayed,
            active_step=d.active_step,
            breaks_today=d.breaks_today,
            next_break=d.next_break + 7 * DAY_S if d.next_break is not None else None,
            next_break_unknown=d.next_break_unknown,
        )
        for d in _make_paired_study(days=36, per_day=5, p_sent=0.65, p_held=0.35, seed=3)
    ]
    combined = p5_rows + h1_rows
    now = h1_start + 40 * DAY_S

    # Without since=, P5's 7 unrandomized days trigger the local pairing-imbalance warning.
    mixed = evaluate_h1(combined, now=now, tz=UTC, n_resamples=500)
    assert mixed.pairing_imbalanced_days == 7
    assert any("since=" in w for w in mixed.warnings)

    # With since=h1_start, P5 is excluded cleanly.
    clean = evaluate_h1(combined, since=h1_start, now=now, tz=UTC, n_resamples=500)
    assert clean.pairing_imbalanced_days == 0
    assert clean.sent_known + clean.held_known == 180


def test_end_to_end_rules_store_evaluate_and_score_once_with_public_format_guard(
    tmp_path: Path,
) -> None:
    pace_dir = tmp_path / "pace"
    cfg = PaceConfig(
        settings=Settings(hold_back_pairs=True, quiet_hours=None),
        h1_active=True,
        h1_scored_at=None,
    )
    save_config(pace_dir, cfg)

    # Simulate 30 days x 6 paired decisions = 180 decisions through real PaceRules + PaceStore.
    rng = random.Random(1234)  # noqa: S311 - deterministic end-to-end simulation
    rules = PaceRules(cfg.settings, tz=UTC, coin=lambda: rng.randrange(2) == 0)
    t = BASE_DT.timestamp()
    with PaceStore(pace_dir) as store:
        for day_idx in range(30):
            day_t = BASE_DT.timestamp() + day_idx * DAY_S
            # Prime start of day with 10m idle gap via measured sleep from previous day.
            if day_idx > 0:
                res = rules.step(
                    Sample(now=day_t, idle_seconds=0.0, busy=(), slept_seconds=day_t - t)
                )
                store.apply_step(
                    day_t,
                    res,
                    state=rules.state,
                    status=None,
                    paused_until=None,
                    active_nudge_id=None,
                    off=False,
                )
            else:
                res = rules.step(Sample(now=day_t, idle_seconds=0.0, busy=()))
                store.apply_step(
                    day_t,
                    res,
                    state=rules.state,
                    status=None,
                    paused_until=None,
                    active_nudge_id=None,
                    off=False,
                )
            t = day_t
            for _ in range(6):
                # Work 50 minutes to trigger 50-minute decision.
                last_res = None
                for _ in range(50):
                    t += MIN_S
                    last_res = rules.step(Sample(now=t, idle_seconds=0.0, busy=()))
                    status: DecisionStatus | None = None
                    if last_res.decision is not None:
                        status = "sent" if last_res.decision.action == "send" else "held back"
                    store.apply_step(
                        t,
                        last_res,
                        state=rules.state,
                        status=status,
                        paused_until=None,
                        active_nudge_id=None,
                        off=False,
                    )
                assert last_res is not None
                assert last_res.decision is not None
                # Sent breaks 75% of the time immediately (within 10m); held back breaks 25%.
                take_now = rng.random() < (0.75 if last_res.decision.action == "send" else 0.25)
                if not take_now:
                    # Keep working 12 minutes so break starts outside the 10-minute window.
                    for _ in range(12):
                        t += MIN_S
                        r_w = rules.step(Sample(now=t, idle_seconds=0.0, busy=()))
                        store.apply_step(
                            t,
                            r_w,
                            state=rules.state,
                            status=None,
                            paused_until=None,
                            active_nudge_id=None,
                            off=False,
                        )
                # Take a 5-minute break so next stretch starts fresh.
                last_in = t
                for _ in range(5):
                    t += MIN_S
                    r_b = rules.step(Sample(now=t, idle_seconds=t - last_in, busy=()))
                    store.apply_step(
                        t,
                        r_b,
                        state=rules.state,
                        status=None,
                        paused_until=None,
                        active_nudge_id=None,
                        off=False,
                    )

        # Record 3 pause days in 7 to verify NFR-004 propagates to public summary.
        store.record_pause_day("2026-07-02", "paused")
        store.record_pause_day("2026-07-04", "paused")
        store.record_pause_day("2026-07-06", "off")

    score_now = t + 3600.0
    # Read-only store_progress and evaluate_store leave directory untouched (no lock file created).
    before_entries = sorted(p.name for p in pace_dir.iterdir())
    prog = store_progress(pace_dir, now=score_now, tz=UTC)
    assert prog.ready is True
    assert prog.settled_known == 180
    preview = evaluate_store(pace_dir, now=score_now, tz=UTC, n_resamples=1000)
    assert sorted(p.name for p in pace_dir.iterdir()) == before_entries
    assert preview.public.outcome == "shown"
    assert preview.public.stopped_by_nfr004 is True
    assert preview.sent_known + preview.held_known == 180
    assert load_config(pace_dir).h1_scored_at is None

    # score_h1_once scores, records h1_scored_at, turns hold_back_pairs off, and refuses re-scoring.
    final = score_h1_once(pace_dir, now=score_now, tz=UTC, n_resamples=1000)
    assert final.public == preview.public
    updated = load_config(pace_dir)
    assert updated.h1_scored_at == pytest.approx(score_now)
    assert updated.settings.hold_back_pairs is False

    with pytest.raises(H1AlreadyScored):
        score_h1_once(pace_dir, now=score_now + 60.0, tz=UTC, n_resamples=1000)

    # Verify FR-016: rows are retained for 14 days after scoring and expire after 14 days.
    with PaceStore(pace_dir) as store:
        assert store.expire(score_now + 13 * DAY_S, config=updated, tz=UTC) == (0, 0)
        deleted, _ = store.expire(score_now + 15 * DAY_S, config=updated, tz=UTC)
        assert deleted > 0

    # Verify D9 / "What may be published": PublicH1Summary has 5 fixed fields and no private data.
    assert [f.name for f in dataclasses.fields(PublicH1Summary)] == [
        "outcome",
        "lift_points",
        "ci_low_points",
        "ci_high_points",
        "stopped_by_nfr004",
    ]
    pub_text = format_public_h1(final.public)
    assert "180" not in pub_text
    assert "2026-" not in pub_text
    assert "local" not in pub_text.lower()

    # Local report explicitly warns DO NOT PUBLISH.
    local_text = format_local_h1(final)
    assert "DO NOT PUBLISH" in local_text
    assert "Fisher p=" in local_text


def test_public_h1_format_passes_push_checks_for_all_outcomes() -> None:
    import scripts.push_checks as pc

    for outcome in ("shown", "refuted", "not shown"):
        for stopped in (False, True):
            summary = PublicH1Summary(
                outcome=outcome,  # type: ignore[arg-type]
                lift_points=18.4,
                ci_low_points=4.2,
                ci_high_points=32.1,
                stopped_by_nfr004=stopped,
            )
            text = format_public_h1(summary)
            for line in text.splitlines():
                assert not pc.FIGURE.search(line), f"FIGURE matched: {line}"
                assert not pc.FIGURE_TABLE.search(line), f"FIGURE_TABLE matched: {line}"
                assert not pc.HOME_PATH.search(line), f"HOME_PATH matched: {line}"
                assert not pc.EMAIL.search(line), f"EMAIL matched: {line}"
