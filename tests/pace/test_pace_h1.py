"""Tests for H1 statistical evaluator on invented data (NFR-001, NFR-002, NFR-004, D9, D16)."""

from __future__ import annotations

import dataclasses
import math
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ypka.pace import (
    BusySpan,
    DecisionStatus,
    H1AlreadyScored,
    H1NotReady,
    H1NotScored,
    H1NotStarted,
    H1ResultDeleted,
    PaceConfig,
    PaceRules,
    PaceStore,
    PublicH1Summary,
    Sample,
    Settings,
    StoredDecision,
    StoreUnreadable,
    any_annoyance_stop,
    check_first_week_feasibility,
    classify_outcome,
    evaluate_h1,
    evaluate_store,
    fisher_exact_two_sided,
    forget,
    format_local_h1,
    format_public_h1,
    h1_progress,
    load_config,
    save_config,
    score_h1_once,
    start_h1,
    status,
    store_progress,
)
from ypka.pace.loop import Loop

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
    start_ts: float | None = None,
    failed_rate: float = 0.0,
) -> list[StoredDecision]:
    """Generate synthetic paired within-day 50-minute decisions (NFR-002)."""
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic study
    origin = BASE_DT.timestamp() if start_ts is None else start_ts
    out: list[StoredDecision] = []
    for day_idx in range(days):
        day_start = origin + day_idx * DAY_S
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
                took = rng.random() < p_sent
                nb = t + 180.0 if took else t + 1800.0
                out.append(_dec(t, status=status, next_break=nb))
            else:
                took = rng.random() < p_held
                nb = t + 180.0 if took else None
                out.append(_dec(t, status="held back", next_break=nb))
    return out


# --- Regression tests for review items 1..6 (each fails before this fix) --------------------


def test_young_and_future_decisions_stay_pending_even_if_break_completed() -> None:
    """Item 5: a decision is only known 15m after it; young successes cannot bias the sample."""
    t0 = BASE_DT.timestamp()
    # Six minutes after a decision, even a completed break must stay pending (NFR-001).
    assert classify_outcome(_dec(t0, next_break=t0 + 60.0), now=t0 + 6 * MIN_S) == "pending"
    assert classify_outcome(_dec(t0, unknown=True), now=t0 + 6 * MIN_S) == "pending"
    assert classify_outcome(_dec(t0, next_break=t0), now=t0 + 15 * MIN_S - 1.0) == "pending"
    # A decision timestamped in the future stays pending too.
    assert classify_outcome(_dec(t0 + 120.0, next_break=t0 + 120.0), now=t0) == "pending"

    # At exactly 15 minutes, instant obedience, exact 10m boundary, no_break, and unknown settle.
    assert classify_outcome(_dec(t0, next_break=t0 - 25.0), now=t0 + 15 * MIN_S) == "break"
    assert classify_outcome(_dec(t0, next_break=t0 + 10 * MIN_S), now=t0 + 15 * MIN_S) == "break"
    assert (
        classify_outcome(_dec(t0, next_break=t0 + 10 * MIN_S + 1.0), now=t0 + 15 * MIN_S)
        == "no_break"
    )
    assert classify_outcome(_dec(t0, unknown=True), now=t0 + 15 * MIN_S) == "unknown"
    assert classify_outcome(_dec(t0), now=t0 + 15 * MIN_S) == "no_break"


def test_evaluate_store_refuses_before_scoring_and_replays_exact_scored_result(
    tmp_path: Path,
) -> None:
    """Item 1: evaluate_store cannot peek before score_h1_once sets h1_scored_at."""
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    start_h1(pace_dir, now=t0)

    study = _make_paired_study(days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=7, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    score_now = t0 + 40 * DAY_S
    # Before scoring: store_progress works without peeking, evaluate_store refuses.
    before_entries = sorted(p.name for p in pace_dir.iterdir())
    prog = store_progress(pace_dir, now=score_now, tz=UTC)
    assert prog.ready is True
    assert prog.settled_known == 180
    with pytest.raises(H1NotScored):
        evaluate_store(pace_dir)
    assert sorted(p.name for p in pace_dir.iterdir()) == before_entries

    # Score once, then expire all decisions 15 days later: evaluate_store replays the EXACT
    # stored PublicH1Summary from h1_result without recomputing.
    scored = score_h1_once(pace_dir, now=score_now, tz=UTC, n_resamples=1000)
    assert scored.public.outcome == "shown"
    assert evaluate_store(pace_dir) == scored.public

    updated = load_config(pace_dir)
    with PaceStore(pace_dir) as store:
        deleted, _ = store.expire(score_now + 15 * DAY_S, config=updated, tz=UTC)
        assert deleted == 180
        assert store.decisions() == []

    # Even with all decisions deleted, evaluate_store returns the exact scored PublicH1Summary!
    assert evaluate_store(pace_dir) == scored.public

    # After forget deletes pace.db (and h1_result), evaluate_store reports H1ResultDeleted and
    # H1 cannot be scored again.
    assert forget(pace_dir) is True
    with pytest.raises(H1ResultDeleted):
        evaluate_store(pace_dir)
    with pytest.raises(H1AlreadyScored):
        score_h1_once(pace_dir, now=score_now + 16 * DAY_S, tz=UTC)


def test_crash_between_h1_result_write_and_settings_still_blocks_second_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SPEC 0.7: h1_result is saved first; crash before settings save cannot cause re-scoring."""
    import ypka.pace.h1 as h1_mod

    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    start_h1(pace_dir, now=t0)
    study = _make_paired_study(days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=19, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    def crash_save(*_: object) -> None:
        raise OSError("power lost")

    monkeypatch.setattr(h1_mod, "save_config", crash_save)
    score_now = t0 + 40 * DAY_S
    with pytest.raises(OSError, match="power lost"):
        score_h1_once(pace_dir, now=score_now, tz=UTC, n_resamples=500)

    # h1_scored_at is still None, yet h1_result exists -> replay works, status does NOT ask to
    # score, loop stops holding back & repairs settings, and score_h1_once repairs & refuses.
    assert load_config(pace_dir).h1_scored_at is None
    assert evaluate_store(pace_dir).outcome == "shown"
    assert "please score it" not in status(pace_dir, now=t0 + 91 * DAY_S, tz=UTC)

    # Restore save_config so repair can persist settings.
    monkeypatch.undo()
    with pytest.raises(H1AlreadyScored):
        score_h1_once(pace_dir, now=score_now + 60.0, tz=UTC, n_resamples=500)
    repaired_cfg = load_config(pace_dir)
    assert repaired_cfg.h1_scored_at == pytest.approx(score_now)
    assert repaired_cfg.settings.hold_back_pairs is False

    # Also verify loop.round() itself repairs settings and stops holding back after such a crash.
    save_config(
        pace_dir,
        PaceConfig(
            settings=Settings(hold_back_pairs=True, quiet_hours=None),
            h1_active=True,
            h1_started_at=t0,
            h1_scored_at=None,
        ),
    )

    class _ActiveSignals:
        def idle_seconds(self) -> float:
            return 0.0

        def is_locked(self) -> bool:
            return False

        def slept_since_last_look(self) -> float:
            return 0.0

        def busy(self, now: float) -> tuple[BusySpan, ...] | None:
            return None

    class _FakeNudger:
        def __init__(self) -> None:
            self.shown: list[str] = []

        def show(self, rule: str, nudge_id: str) -> bool:
            self.shown.append(rule)
            return True

        def recall(self, nudge_id: str) -> bool:
            return True

    nudger = _FakeNudger()
    loop = Loop(
        pace_dir,
        _ActiveSignals(),
        nudger=lambda: nudger,  # type: ignore[arg-type,return-value]
        tz=UTC,
        coin=lambda: False,
    )
    run_at = t0 + 41 * DAY_S
    for i in range(51):
        loop.round(run_at + i * MIN_S)
    assert nudger.shown == ["first"]
    assert load_config(pace_dir).h1_scored_at == pytest.approx(score_now)
    assert load_config(pace_dir).settings.hold_back_pairs is False


def test_locked_database_raises_store_unreadable_not_deleted(tmp_path: Path) -> None:
    """Review 3 item 1: database lock OperationalError must raise StoreUnreadable, not Deleted."""
    import sqlite3

    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    start_h1(pace_dir, now=t0)
    study = _make_paired_study(days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=23, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()
    score_h1_once(pace_dir, now=t0 + 40 * DAY_S, tz=UTC, n_resamples=500)

    # Hold an exclusive write transaction on pace.db from another connection.
    locker = sqlite3.connect(pace_dir / "pace.db")
    try:
        locker.execute("BEGIN EXCLUSIVE")
        with pytest.raises(StoreUnreadable):
            evaluate_store(pace_dir)
    finally:
        locker.rollback()
        locker.close()


def test_scoring_after_week_16_with_leftover_rows_always_closes_not_shown(
    tmp_path: Path,
) -> None:
    """Review 3 item 3: at >= 16w, score_h1_once stores 'not shown' without computing leftovers."""
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    save_config(
        pace_dir,
        PaceConfig(
            settings=Settings(hold_back_pairs=True),
            retention_days=100,
            h1_active=True,
            h1_started_at=t0,
        ),
    )
    # 28 days x 6 decisions = 168 decisions with strong +60pp lift, still in DB due to 100d cap.
    study = _make_paired_study(days=28, per_day=6, p_sent=0.85, p_held=0.20, seed=29, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    # At week 16 (112 days from start), leftover rows must NOT produce "shown, +65".
    at_16w = t0 + 112 * DAY_S
    report = score_h1_once(pace_dir, now=at_16w, tz=UTC, n_resamples=500)
    assert report.public.outcome == "not shown"
    assert report.public.lift_points is None
    assert report.public.ci_low_points is None
    assert report.public.ci_high_points is None
    assert evaluate_store(pace_dir) == report.public


def test_h1_active_without_h1_started_at_does_not_keep_rows_forever(tmp_path: Path) -> None:
    """Review 3 item 4: h1_active=True with no h1_started_at uses normal retention."""
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    cfg = PaceConfig(h1_active=True, h1_started_at=None, h1_scored_at=None, retention_days=14)
    save_config(pace_dir, cfg)
    with PaceStore(pace_dir) as store:
        for i in range(5):
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (t0 + i * DAY_S, "first", "sent", 0, 50, 0, None, 0),
            )
        store._db.commit()
        deleted, _ = store.expire(t0 + 30 * DAY_S, config=cfg, tz=UTC)
        assert deleted == 5
        assert store.decisions() == []


@pytest.mark.parametrize(
    ("h1_active", "started_offset", "scored_offset", "run_offset"),
    [
        # Three hand-edited settings.toml cases without a valid active started H1 window:
        (False, None, None, 0.0),  # hold_back_pairs=True, never started
        (True, None, None, 0.0),  # h1_active=True, missing h1_started_at
        (False, 0.0, None, DAY_S),  # h1_started_at set, h1_active=False
        # Outside the 12-week window or already scored:
        (True, DAY_S, None, 0.0),  # before h1_started_at
        (True, 0.0, DAY_S, 2 * DAY_S),  # already scored
        (True, 0.0, None, 84 * DAY_S + MIN_S),  # 12 weeks + 1 minute
    ],
)
def test_loop_never_holds_back_outside_active_started_unscored_12w_window(
    tmp_path: Path,
    h1_active: bool,
    started_offset: float | None,
    scored_offset: float | None,
    run_offset: float,
) -> None:
    """Review item 2: loop holds back ONLY inside active, started, unscored [start, start+12w)."""
    t0 = BASE_DT.timestamp()
    pace_dir = tmp_path / "pace"
    started = None if started_offset is None else t0 + started_offset
    scored = None if scored_offset is None else t0 + scored_offset
    save_config(
        pace_dir,
        PaceConfig(
            settings=Settings(hold_back_pairs=True, quiet_hours=None),
            h1_active=h1_active,
            h1_started_at=started,
            h1_scored_at=scored,
        ),
    )

    class _ActiveSignals:
        def idle_seconds(self) -> float:
            return 0.0

        def is_locked(self) -> bool:
            return False

        def slept_since_last_look(self) -> float:
            return 0.0

        def busy(self, now: float) -> tuple[BusySpan, ...] | None:
            return None

    class _FakeNudger:
        def __init__(self) -> None:
            self.shown: list[str] = []

        def show(self, rule: str, nudge_id: str) -> bool:
            self.shown.append(rule)
            return True

        def recall(self, nudge_id: str) -> bool:
            return True

    nudger = _FakeNudger()
    loop = Loop(
        pace_dir,
        _ActiveSignals(),
        nudger=lambda: nudger,  # type: ignore[arg-type,return-value]
        tz=UTC,
        coin=lambda: False,
    )
    decision_at = t0 + run_offset
    start_round = decision_at - 50 * MIN_S
    for i in range(51):
        loop.round(start_round + i * MIN_S)

    assert nudger.shown == ["first"]
    with PaceStore(pace_dir) as store:
        decs = store.decisions()
    assert len(decs) == 1
    assert decs[0].status == "sent"


def test_unscored_h1_status_prompt_and_four_week_retention_cap(tmp_path: Path) -> None:
    """SPEC 0.7: 4w grace after 12w even if unscored; earlier of (scored+2w, end+4w) wins."""
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    start_h1(pace_dir, now=t0)
    study = _make_paired_study(days=12, per_day=4, p_sent=0.75, p_held=0.25, seed=5, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    cfg = load_config(pace_dir)
    # At 12w + 1d (unscored): status asks to score, rows are kept.
    at_12w_1d = t0 + 85 * DAY_S
    st_text = status(pace_dir, now=at_12w_1d, tz=UTC)
    assert "H1 is over" in st_text
    assert "score" in st_text
    with PaceStore(pace_dir) as store:
        assert store.expire(at_12w_1d, config=cfg, tz=UTC) == (0, 0)

    # Earlier-date cap: if scored late at week 15 (105d), rows still expire at 16w (112d),
    # NOT at week 17 (119d = scored + 14d).
    late_scored_cfg = PaceConfig(
        settings=cfg.settings,
        h1_active=True,
        h1_started_at=t0,
        h1_scored_at=t0 + 105 * DAY_S,
    )
    with PaceStore(pace_dir) as store:
        assert store.expire(t0 + 111 * DAY_S, config=late_scored_cfg, tz=UTC) == (0, 0)
        # Verify cutoff applies at 113d even when scored at 105d (113d < 119d, but 113d > 112d).
        deleted_early, _ = store.expire(t0 + 113 * DAY_S, config=late_scored_cfg, tz=UTC)
        assert deleted_early == len(study)

    # At 16w + 1d (unscored): normal deletion applies too, and scoring on expired rows closes as
    # "not shown" with None lift/CI.
    at_16w_1d = t0 + 113 * DAY_S
    with PaceStore(pace_dir) as store:
        store._db.execute(
            "INSERT INTO decisions"
            " (time, rule, status, delayed, active_step, breaks_today,"
            " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (t0 + DAY_S, "first", "sent", 0, 50, 0, None, 0),
        )
        store._db.commit()
        deleted, _ = store.expire(at_16w_1d, config=cfg, tz=UTC)
        assert deleted == 1

    late_report = score_h1_once(pace_dir, now=at_16w_1d, tz=UTC)
    assert late_report.public.outcome == "not shown"
    assert late_report.public.lift_points is None
    assert evaluate_store(pace_dir) == late_report.public


def test_h1_started_at_excludes_trial_week_from_horizon_and_requires_h1_active(
    tmp_path: Path,
) -> None:
    """Item 2: h1_started_at anchors the 12-week clock and requires H1 to be switched on."""
    pace_dir = tmp_path / "pace"
    trial_start = BASE_DT.timestamp()
    # Older settings.toml without h1_started_at loads cleanly with hold-back off.
    save_config(pace_dir, PaceConfig(settings=Settings(hold_back_pairs=False), h1_active=False))
    loaded = load_config(pace_dir)
    assert loaded.h1_started_at is None
    assert loaded.settings.hold_back_pairs is False

    # Trial week: 7 single-decision unrandomized days (difference per day is 1, not >1).
    trial_rows = [_dec(trial_start + d * DAY_S, status="sent", next_break=None) for d in range(7)]
    with PaceStore(pace_dir) as store:
        for d in trial_rows:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    # Refuses to score while H1 is not switched on (h1_active=False).
    with pytest.raises(H1NotStarted):
        score_h1_once(pace_dir, now=trial_start + 90 * DAY_S, tz=UTC)

    # Switch H1 on at day 7; add 20 H1 days (40 decisions).
    h1_start = trial_start + 7 * DAY_S
    start_h1(pace_dir, now=h1_start)
    h1_rows = _make_paired_study(
        days=20, per_day=2, p_sent=0.60, p_held=0.40, seed=13, start_ts=h1_start
    )
    with PaceStore(pace_dir) as store:
        for d in h1_rows:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    # Day 78 of H1 (= day 85 from trial_start) must NOT be ready yet!
    day_78 = h1_start + 78 * DAY_S
    prog_78 = store_progress(pace_dir, now=day_78, tz=UTC)
    assert prog_78.ready is False
    assert prog_78.settled_known == 40  # trial rows excluded
    assert prog_78.elapsed_days == pytest.approx(78.0)

    # At day 84 from h1_start (12 weeks), H1 becomes ready and excludes all 7 trial rows.
    day_84 = h1_start + 84 * DAY_S
    assert store_progress(pace_dir, now=day_84, tz=UTC).ready is True
    report = score_h1_once(pace_dir, now=day_84, tz=UTC, n_resamples=1000)
    assert report.sent_known + report.held_known == 40


def test_twelve_weeks_always_closes_as_not_shown_and_loop_stops_holding_back(
    tmp_path: Path,
) -> None:
    """Item 3 & Ruling A: at 12 weeks H1 closes even on degenerate data, and loop stops holding."""
    t0 = BASE_DT.timestamp()
    horizon_end = t0 + 84 * DAY_S

    # One-arm only or a single day at 12 weeks still closes cleanly as "not shown" with None CI.
    one_arm = [
        _dec(t0 + i * DAY_S, status="sent", next_break=t0 + i * DAY_S + 60.0) for i in range(5)
    ]
    assert h1_progress(one_arm, now=horizon_end, started_at=t0, tz=UTC).ready is True
    closed = evaluate_h1(one_arm, now=horizon_end, started_at=t0, tz=UTC)
    assert closed.public == PublicH1Summary(
        outcome="not shown",
        lift_points=None,
        ci_low_points=None,
        ci_high_points=None,
        stopped_by_nfr004=False,
    )
    assert "not enough data to estimate" in format_public_h1(closed.public)
    assert "DO NOT PUBLISH" in format_local_h1(closed)

    # Loop test: coin always returns False (would hold back), yet at 12 weeks + 1 minute
    # nothing is held back even though settings.toml still has hold_back_pairs=True.
    pace_dir = tmp_path / "pace"
    save_config(
        pace_dir,
        PaceConfig(
            settings=Settings(hold_back_pairs=True, quiet_hours=None),
            h1_active=True,
            h1_started_at=t0,
        ),
    )

    class _ActiveSignals:
        def idle_seconds(self) -> float:
            return 0.0

        def is_locked(self) -> bool:
            return False

        def slept_since_last_look(self) -> float:
            return 0.0

        def busy(self, now: float) -> tuple[BusySpan, ...] | None:
            return None

    class _FakeNudger:
        def __init__(self) -> None:
            self.shown: list[str] = []

        def show(self, rule: str, nudge_id: str) -> bool:
            self.shown.append(rule)
            return True

        def recall(self, nudge_id: str) -> bool:
            return True

    nudger = _FakeNudger()
    loop = Loop(
        pace_dir,
        _ActiveSignals(),
        nudger=lambda: nudger,  # type: ignore[arg-type,return-value]
        tz=UTC,
        coin=lambda: False,
    )
    # Start 50 minutes before 12w+1m so the 50-minute decision lands at 12w+1m.
    start_round = horizon_end + MIN_S - 50 * MIN_S
    for i in range(51):
        loop.round(start_round + i * MIN_S)

    assert nudger.shown == ["first"]
    with PaceStore(pace_dir) as store:
        decs = store.decisions()
    assert len(decs) == 1
    assert decs[0].status == "sent"


def test_small_studies_below_10_days_or_40_decisions_never_get_firm_verdict() -> None:
    """Item 4 & Ruling B: < 10 days or < 40 known decisions always returns 'not shown'."""
    t0 = BASE_DT.timestamp()
    horizon_end = t0 + 84 * DAY_S

    # 4 decisions on 2 days with +100pp lift: raw CI is [+100, +100], published MUST be "not shown".
    tiny = [
        _dec(t0, status="sent", next_break=t0 + 60.0),
        _dec(t0 + 3600.0, status="held back", next_break=None),
        _dec(t0 + DAY_S, status="sent", next_break=t0 + DAY_S + 60.0),
        _dec(t0 + DAY_S + 3600.0, status="held back", next_break=None),
    ]
    r_tiny = evaluate_h1(tiny, now=horizon_end, started_at=t0, tz=UTC, n_resamples=500)
    assert r_tiny.raw_outcome == "shown"
    assert r_tiny.sufficient_sample is False
    assert r_tiny.public.outcome == "not shown"

    # 9 days x 6 decisions = 54 decisions (< 10 days): still "not shown" even with 0pp lift.
    nine_days = [
        _dec(
            t0 + d * DAY_S + s * 3600.0,
            status="sent" if s % 2 == 0 else "held back",
            next_break=None,
        )
        for d in range(9)
        for s in range(6)
    ]
    r_9d = evaluate_h1(nine_days, now=horizon_end, started_at=t0, tz=UTC, n_resamples=500)
    assert r_9d.raw_outcome == "refuted"
    assert r_9d.sufficient_sample is False
    assert r_9d.public.outcome == "not shown"

    # 12 days x 2 decisions = 24 decisions (< 40 decisions): still "not shown".
    few_decs = [
        _dec(
            t0 + d * DAY_S + s * 3600.0,
            status="sent" if s == 0 else "held back",
            next_break=t0 + d * DAY_S + 60.0 if s == 0 else None,
        )
        for d in range(12)
        for s in range(2)
    ]
    r_24 = evaluate_h1(few_decs, now=horizon_end, started_at=t0, tz=UTC, n_resamples=500)
    assert r_24.raw_outcome == "shown"
    assert r_24.sufficient_sample is False
    assert r_24.public.outcome == "not shown"


def test_late_scoring_caps_at_first_180_and_week14_excludes_week13_while_settling_last_15m() -> (
    None
):
    """Item 6 & SPEC 0.6: first 180 known count; week-14 scoring excludes week 13 & settles edge."""
    t0 = BASE_DT.timestamp()
    # Part 1: 240 known decisions (40 days x 6/day): scoring at 240 matches scoring at first 180.
    full_240 = _make_paired_study(
        days=40, per_day=6, p_sent=0.65, p_held=0.35, seed=21, start_ts=t0
    )
    first_180 = full_240[:180]
    r_180 = evaluate_h1(first_180, now=t0 + 45 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    r_240 = evaluate_h1(full_240, now=t0 + 45 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    assert r_240.sent_known + r_240.held_known == 180
    assert r_240.excess_ignored == 60
    assert r_240.public == r_180.public

    # Part 2: Score at week 14 with week-13 unrandomized rows AND a decision 5m before week-12 end
    # whose break begins 2m after week-12 end (still settles as a break by NFR-001).
    horizon_end = t0 + 84 * DAY_S
    in_window = _make_paired_study(
        days=15, per_day=4, p_sent=0.70, p_held=0.30, seed=31, start_ts=t0
    )  # 60 known decisions
    last_5m = _dec(
        horizon_end - 5 * MIN_S,
        status="sent",
        next_break=horizon_end + 2 * MIN_S,  # 7 min after decision -> within 10m window
    )
    week_13_unrandomized = [
        _dec(horizon_end + d * DAY_S + s * 3600.0, status="sent", next_break=None)
        for d in range(7)
        for s in range(4)
    ]
    week_14_now = t0 + 98 * DAY_S
    r_w14 = evaluate_h1(
        [*in_window, last_5m, *week_13_unrandomized],
        now=week_14_now,
        started_at=t0,
        tz=UTC,
        n_resamples=1000,
    )
    assert r_w14.sent_known + r_w14.held_known == 61  # 60 + last_5m; all 28 week-13 rows excluded
    assert r_w14.pairing_imbalanced_days == 0


# --- Core statistical & NFR-001 / NFR-002 / NFR-004 / D9 tests ------------------------------


def test_fisher_exact_two_sided_matches_known_values() -> None:
    assert fisher_exact_two_sided(0, 90, 0, 90) == pytest.approx(1.0)
    assert fisher_exact_two_sided(2, 88, 1, 89) == pytest.approx(1.0)
    expected = 2.0 * math.comb(90, 8) / math.comb(180, 8)
    assert fisher_exact_two_sided(8, 82, 0, 90) == pytest.approx(expected)
    assert fisher_exact_two_sided(8, 82, 0, 90) < 0.01


def test_h1_shown_with_itt_failed_and_firm_ignored() -> None:
    t0 = BASE_DT.timestamp()
    decisions = _make_paired_study(
        days=36, per_day=5, p_sent=0.65, p_held=0.35, failed_rate=0.10, seed=7, start_ts=t0
    )
    for i in range(20):
        t = t0 + i * DAY_S + 5400.0
        decisions.append(_dec(t, rule="firm", status="sent", next_break=t + 60.0))

    report = evaluate_h1(decisions, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=2000)
    assert report.trusted is True
    assert report.sufficient_sample is True
    assert report.public.outcome == "shown"
    assert report.public.ci_low_points is not None
    assert report.public.ci_low_points > 0.0
    assert report.public.lift_points is not None
    assert report.public.lift_points > 15.0
    assert report.public.stopped_by_nfr004 is False
    assert report.firm_ignored == 20
    assert report.sent_failed > 0
    assert report.sent_known + report.held_known == 180


def test_h1_refuted_and_shown_precedence_and_not_shown_verdicts() -> None:
    t0 = BASE_DT.timestamp()
    # Refuted: 0pp lift every day across 36 days -> CI tightly around 0 (< 10pp).
    exact_zero: list[StoredDecision] = []
    for day_idx in range(36):
        dt = t0 + day_idx * DAY_S
        for slot, (arm_status, broke) in enumerate(
            [
                ("sent", True),
                ("held back", True),
                ("sent", False),
                ("held back", False),
                ("sent", False),
                ("held back", False),
            ]
        ):
            ts = dt + slot * 3600.0
            exact_zero.append(_dec(ts, status=arm_status, next_break=ts + 120.0 if broke else None))
    r_ref = evaluate_h1(exact_zero, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    assert r_ref.public.outcome == "refuted"
    assert r_ref.public.ci_high_points is not None
    assert r_ref.public.ci_high_points < 10.0

    # Shown precedence when CI is strictly positive AND below 10 points (e.g. [+2, +8]).
    small_pos: list[StoredDecision] = []
    for day_idx in range(36):
        dt = t0 + day_idx * DAY_S
        for slot in range(6):
            ts = dt + slot * 3600.0
            if slot % 2 == 0:
                broke = (day_idx * 3 + slot // 2) % 20 < 12  # 60%
                small_pos.append(_dec(ts, status="sent", next_break=ts + 60.0 if broke else None))
            else:
                broke = (day_idx * 3 + slot // 2) % 20 < 11  # 55%
                small_pos.append(
                    _dec(ts, status="held back", next_break=ts + 60.0 if broke else None)
                )
    r_pos = evaluate_h1(small_pos, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=2000)
    assert r_pos.public.ci_low_points is not None
    assert r_pos.public.ci_high_points is not None
    assert r_pos.public.ci_low_points > 0.0
    assert r_pos.public.ci_high_points < 10.0
    assert r_pos.public.outcome == "shown"

    # Not shown: >= 10 days and >= 40 decisions at 12w, CI straddles 0 and reaches >= 10pp.
    ambig: list[StoredDecision] = []
    for day_idx in range(12):
        dt = t0 + day_idx * 6 * DAY_S
        s_broke = day_idx < 7
        h_broke = day_idx < 6
        for s in range(4):
            ts = dt + s * 3600.0
            arm: DecisionStatus = "sent" if s % 2 == 0 else "held back"
            broke = s_broke if arm == "sent" else h_broke
            ambig.append(_dec(ts, status=arm, next_break=ts + 60.0 if broke else None))
    r_amb = evaluate_h1(ambig, now=t0 + 84 * DAY_S, started_at=t0, tz=UTC, n_resamples=2000)
    assert r_amb.sufficient_sample is True
    assert r_amb.public.ci_low_points is not None
    assert r_amb.public.ci_high_points is not None
    assert r_amb.public.ci_low_points <= 0.0
    assert r_amb.public.ci_high_points >= 10.0
    assert r_amb.public.outcome == "not shown"


def test_unpaired_last_decision_of_odd_day_is_kept_in_overall_share() -> None:
    t0 = BASE_DT.timestamp()
    decisions: list[StoredDecision] = []
    for day_idx in range(60):
        dt = t0 + day_idx * DAY_S
        decisions.append(_dec(dt, status="sent", next_break=dt + 60.0))
        decisions.append(_dec(dt + 3600.0, status="held back", next_break=None))
        extra_arm: DecisionStatus = "sent" if day_idx % 2 == 0 else "held back"
        decisions.append(_dec(dt + 7200.0, status=extra_arm, next_break=None))

    report = evaluate_h1(decisions, now=t0 + 65 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    assert report.sent_known == 90
    assert report.held_known == 90
    assert report.public.lift_points == pytest.approx(100.0 * (60 / 90 - 0 / 90))


def test_readiness_guard_prevents_early_peeking_and_h1_progress_hides_outcomes() -> None:
    t0 = BASE_DT.timestamp()
    decisions = _make_paired_study(
        days=10, per_day=4, p_sent=0.80, p_held=0.20, seed=5, start_ts=t0
    )
    prog = h1_progress(decisions, now=t0 + 12 * DAY_S, started_at=t0, tz=UTC)
    assert prog.ready is False
    assert prog.settled_known == 40
    field_names = {f.name for f in dataclasses.fields(prog)}
    assert not (field_names & {"lift_points", "sent_breaks", "held_breaks", "outcome"})

    with pytest.raises(H1NotReady):
        evaluate_h1(decisions, now=t0 + 12 * DAY_S, started_at=t0, tz=UTC)


def test_first_week_feasibility_check() -> None:
    start = BASE_DT.timestamp()
    low = [_dec(start + i * 10_000.0, status="sent") for i in range(14)]
    assert check_first_week_feasibility(low, start=start, now=start + 7 * DAY_S).feasible is False

    enough = [_dec(start + i * 10_000.0, status="sent") for i in range(15)]
    ok = check_first_week_feasibility(enough, start=start, now=start + 7 * DAY_S)
    assert ok.feasible is True
    assert ok.projected_12_weeks == 180


def test_differential_unknown_outcomes_marks_untrusted_and_blocks_shown() -> None:
    t0 = BASE_DT.timestamp()
    decisions = _make_paired_study(
        days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=9, start_ts=t0
    )
    for i in range(15):
        decisions.append(_dec(t0 + i * DAY_S + 20_000.0, status="sent", unknown=True))

    report = evaluate_h1(decisions, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    assert report.raw_outcome == "shown"
    assert report.trusted is False
    assert report.unknown_balance_p < 0.05
    assert report.public.outcome == "not shown"
    assert any("not trusted" in w for w in report.warnings)


def test_any_annoyance_stop_checks_every_rolling_7_day_window() -> None:
    assert any_annoyance_stop([]) is False
    assert any_annoyance_stop(["2026-06-01", "2026-06-04", "2026-06-08"]) is False
    assert any_annoyance_stop(["2026-06-01", "2026-06-04", "2026-06-07"]) is True
    early = [("2026-06-01", "paused"), ("2026-06-02", "off"), ("2026-06-03", "paused")]
    assert any_annoyance_stop(early) is True


def test_cluster_bootstrap_reflects_day_correlation() -> None:
    t0 = BASE_DT.timestamp()
    tight: list[StoredDecision] = []
    clustered: list[StoredDecision] = []
    for day_idx in range(36):
        dt = t0 + day_idx * DAY_S
        for slot in range(6):
            ts = dt + slot * 3600.0
            arm: DecisionStatus = "sent" if slot % 2 == 0 else "held back"
            broke_tight = slot < 2
            tight.append(_dec(ts, status=arm, next_break=ts + 60.0 if broke_tight else None))
            broke_cl = (arm == "sent") if day_idx % 2 == 0 else (arm == "held back")
            clustered.append(_dec(ts, status=arm, next_break=ts + 60.0 if broke_cl else None))

    r_tight = evaluate_h1(tight, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    r_cl = evaluate_h1(clustered, now=t0 + 40 * DAY_S, started_at=t0, tz=UTC, n_resamples=1000)
    assert r_tight.public.ci_high_points is not None
    assert r_tight.public.ci_low_points is not None
    assert r_cl.public.ci_high_points is not None
    assert r_cl.public.ci_low_points is not None
    assert (r_tight.public.ci_high_points - r_tight.public.ci_low_points) == pytest.approx(0.0)
    assert (r_cl.public.ci_high_points - r_cl.public.ci_low_points) > 40.0


def test_end_to_end_rules_store_start_score_once_and_retention(tmp_path: Path) -> None:
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    save_config(pace_dir, PaceConfig(settings=Settings(quiet_hours=None)))
    cfg = start_h1(pace_dir, now=t0)
    assert cfg.h1_active is True
    assert cfg.h1_started_at == pytest.approx(t0)
    assert cfg.settings.hold_back_pairs is True

    rng = random.Random(1234)  # noqa: S311 - deterministic end-to-end simulation
    rules = PaceRules(cfg.settings, tz=UTC, coin=lambda: rng.randrange(2) == 0)
    t = t0
    with PaceStore(pace_dir) as store:
        for day_idx in range(30):
            day_t = t0 + day_idx * DAY_S
            slept = (day_t - t) if day_idx > 0 else 0.0
            res = rules.step(Sample(now=day_t, idle_seconds=0.0, busy=(), slept_seconds=slept))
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
                take_now = rng.random() < (0.75 if last_res.decision.action == "send" else 0.25)
                if not take_now:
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

        store.record_pause_day("2026-07-02", "paused")
        store.record_pause_day("2026-07-04", "paused")
        store.record_pause_day("2026-07-06", "off")

    score_now = t + 3600.0
    final = score_h1_once(pace_dir, now=score_now, tz=UTC, n_resamples=1000)
    assert final.public.outcome == "shown"
    assert final.public.stopped_by_nfr004 is True
    assert final.sent_known + final.held_known == 180

    updated = load_config(pace_dir)
    assert updated.h1_scored_at == pytest.approx(score_now)
    assert updated.h1_started_at == pytest.approx(t0)
    assert updated.settings.hold_back_pairs is False

    # Replay via read-only evaluate_store matches identically; second score_h1_once refuses.
    assert evaluate_store(pace_dir) == final.public
    with pytest.raises(H1AlreadyScored):
        score_h1_once(pace_dir, now=score_now + 60.0, tz=UTC, n_resamples=1000)

    # FR-016: rows are kept for 14 days after scoring and expire after 14 days, while the stored
    # h1_result summary remains replayable until forget.
    with PaceStore(pace_dir) as store:
        assert store.expire(score_now + 13 * DAY_S, config=updated, tz=UTC) == (0, 0)
        deleted, _ = store.expire(score_now + 15 * DAY_S, config=updated, tz=UTC)
        assert deleted > 0
    assert evaluate_store(pace_dir) == final.public


def test_public_h1_format_passes_push_checks_for_all_outcomes_including_unestimable() -> None:
    import scripts.push_checks as pc

    cases = [
        PublicH1Summary("shown", 18.4, 4.2, 32.1, False),
        PublicH1Summary("refuted", 1.2, -5.0, 7.4, True),
        PublicH1Summary("not shown", 4.0, -3.5, 11.5, False),
        PublicH1Summary("not shown", None, None, None, False),
        PublicH1Summary("not shown", None, None, None, True),
    ]
    for summary in cases:
        text = format_public_h1(summary)
        for line in text.splitlines():
            assert not pc.FIGURE.search(line), f"FIGURE matched: {line}"
            assert not pc.FIGURE_TABLE.search(line), f"FIGURE_TABLE matched: {line}"
            assert not pc.HOME_PATH.search(line), f"HOME_PATH matched: {line}"
            assert not pc.EMAIL.search(line), f"EMAIL matched: {line}"

    with pytest.raises(ValueError, match="not shown"):
        PublicH1Summary("shown", None, None, None, False)


def test_start_h1_refuses_while_stored_h1_result_exists_until_forget(tmp_path: Path) -> None:
    """start_h1 refuses if an h1_result row still exists even after hand-edited settings.toml."""
    pace_dir = tmp_path / "pace"
    t0 = BASE_DT.timestamp()
    start_h1(pace_dir, now=t0)
    study = _make_paired_study(days=36, per_day=5, p_sent=0.70, p_held=0.35, seed=37, start_ts=t0)
    with PaceStore(pace_dir) as store:
        for d in study:
            store._db.execute(
                "INSERT INTO decisions"
                " (time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d.time, d.rule, d.status, 0, d.active_step, 0, d.next_break, 0),
            )
        store._db.commit()

    score_now = t0 + 40 * DAY_S
    score_h1_once(pace_dir, now=score_now, tz=UTC, n_resamples=500)

    # Hand-edit settings.toml removing h1_* lines while h1_result remains in pace.db.
    save_config(pace_dir, PaceConfig())
    with pytest.raises(H1AlreadyScored, match="scored only once"):
        start_h1(pace_dir, now=score_now + DAY_S)

    # Clearing the store with forget allows starting a fresh H1 test.
    assert forget(pace_dir) is True
    fresh = start_h1(pace_dir, now=score_now + DAY_S)
    assert fresh.h1_active is True
    assert fresh.h1_started_at == pytest.approx(score_now + DAY_S)
    assert fresh.settings.hold_back_pairs is True
