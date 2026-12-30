"""H1 statistical test evaluator for pace (NFR-001, NFR-002, NFR-004, D9, D16).

Pre-registered evaluation of whether 50-minute break nudges raise the share of breaks begun
within 10 minutes compared with randomly held-back decisions:
- ``sent`` and ``failed`` count together as the ``sent`` arm (intention-to-treat, D13).
- 90-minute ``firm`` nudges are never held back and are excluded from H1.
- A decision is only known 15 minutes after it (``outcome_window_minutes + break_minutes``):
  younger or future decisions stay ``pending`` even if a break has already completed (NFR-001).
- Once settled, a break counts if it began no later than 10 minutes after the decision,
  including breaks whose last input came just before the nudge (NFR-001).
- Unknown-gap decisions (``next_break_unknown``) are excluded and compared across arms on this
  Mac only via an exact two-sided Fisher test; significant imbalance marks the result untrusted
  and holds the published outcome at ``not shown``.
- H1 begins at ``PaceConfig.h1_started_at`` and runs for at most 12 weeks (D16). Only the first
  180 settled known decisions chronologically within ``[h1_started_at, h1_started_at + 12 weeks)``
  are scored, making the result invariant to when scoring is run.
- At 12 weeks H1 always closes; below 10 days with a known decision or below 40 known decisions
  (or if lift/CI cannot be estimated), the verdict is ``not shown``.
- ``evaluate_store`` refuses until ``score_h1_once`` sets ``h1_scored_at``, preventing peeking
  on live data; ``store_progress`` checks readiness without exposing outcomes.
- Only ``report.public`` (``PublicH1Summary``) may be published (D9).
"""

from __future__ import annotations

import dataclasses
import math
import random
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Literal

from ypka.pace.config import (
    H1_HORIZON_DAYS,
    H1_HORIZON_SECONDS,
    PaceConfig,
    assert_readable_dir,
    has_marker,
    load_config,
    save_config,
)
from ypka.pace.public import H1Outcome, PublicH1Summary, format_public_h1
from ypka.pace.store import (
    ANNOYANCE_THRESHOLD_DAYS,
    ANNOYANCE_WINDOW_DAYS,
    DB_NAME,
    H1_UNSCORED_GRACE_DAYS,
    SECONDS_PER_DAY,
    PaceStore,
    PauseKind,
    StoredDecision,
    StoreUnreadable,
    locked,
)
from ypka.pace.types import Settings

TARGET_DECISIONS = 180
MIN_DECISIONS = 40
MIN_DAYS = 10
HORIZON_WEEKS = 12
HORIZON_DAYS = H1_HORIZON_DAYS
REFUTE_UPPER_POINTS = 10.0
UNKNOWN_BALANCE_ALPHA = 0.05
DEFAULT_RESAMPLES = 10_000
DEFAULT_SEED = 20261230

OutcomeKind = Literal["break", "no_break", "unknown", "pending"]


class H1NotStarted(ValueError):
    """Raised when H1 has not been switched on (``h1_active`` / ``h1_started_at`` missing)."""


class H1NotReady(ValueError):
    """Raised when H1 is scored before 180 settled decisions and before 12 weeks (NFR-002)."""


class H1NotScored(ValueError):
    """Raised when ``evaluate_store`` is called before ``score_h1_once`` sets ``h1_scored_at``."""


class H1AlreadyScored(ValueError):
    """Raised when attempting to score H1 a second time after ``h1_scored_at`` or ``h1_result``."""


class H1ResultDeleted(ValueError):
    """Raised when ``h1_scored_at`` is set but the ``h1_result`` row was deleted (e.g. forget)."""


@dataclass(frozen=True, slots=True)
class FirstWeekFeasibility:
    """Local-only check of whether week-1 volume can reach 180 decisions in 12 weeks (NFR-002)."""

    feasible: bool
    complete_week: bool
    decisions_in_week: int
    projected_12_weeks: int
    required_per_week: float


@dataclass(frozen=True, slots=True)
class H1Progress:
    """Outcome-free readiness check so progress can be inspected without peeking (NFR-002)."""

    ready: bool
    reason: str
    settled_known: int
    unknown: int
    pending: int
    target_decisions: int
    elapsed_days: float
    horizon_days: int
    days_observed: int


@dataclass(frozen=True, slots=True)
class LocalH1Report:
    """Full H1 evaluation for local inspection on this Mac ONLY (NEVER publish; see D9).

    Only ``report.public`` may leave this Mac. ``sent_failed`` counts all in-window 50-minute
    ``failed`` decisions (including any whose outcome ended up unknown).
    """

    public: PublicH1Summary
    raw_outcome: H1Outcome
    trusted: bool
    sufficient_sample: bool
    unknown_balance_p: float
    sent_known: int
    sent_breaks: int
    sent_failed: int
    sent_unknown: int
    held_known: int
    held_breaks: int
    held_unknown: int
    pending: int
    firm_ignored: int
    excess_ignored: int
    days: int
    elapsed_days: float
    pairing_imbalanced_days: int
    warnings: tuple[str, ...]


@dataclass(slots=True)
class _DayTallies:
    sent_known: int = 0
    sent_breaks: int = 0
    held_known: int = 0
    held_breaks: int = 0
    sent_all: int = 0
    held_all: int = 0


def classify_outcome(
    decision: StoredDecision,
    *,
    now: float,
    settings: Settings | None = None,
) -> OutcomeKind:
    """Classify one decision's break outcome under NFR-001.

    A decision is only known 15 minutes after it (``outcome_window_minutes + break_minutes``).
    Younger or future decisions stay ``pending`` regardless of whether a break already completed.
    """
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    cfg = settings or Settings()
    window_s = cfg.outcome_window_minutes * 60.0
    settle_s = (cfg.outcome_window_minutes + cfg.break_minutes) * 60.0

    if now < decision.time + settle_s:
        return "pending"
    if decision.next_break_unknown:
        return "unknown"
    if decision.next_break is not None:
        return "break" if decision.next_break <= decision.time + window_s else "no_break"
    return "no_break"


def any_annoyance_stop(
    paused_days: Iterable[str | tuple[str, PauseKind]],
    *,
    threshold: int = ANNOYANCE_THRESHOLD_DAYS,
    window_days: int = ANNOYANCE_WINDOW_DAYS,
) -> bool:
    """True if any rolling ``window_days`` span contains at least ``threshold`` pause/off days."""
    if threshold < 1 or window_days < 1:
        raise ValueError("threshold and window_days must be at least 1")
    parsed: set[date] = set()
    for item in paused_days:
        day_str = item[0] if isinstance(item, tuple) else item
        parsed.add(date.fromisoformat(day_str))
    ordered = sorted(parsed)
    for i in range(len(ordered) - threshold + 1):
        if (ordered[i + threshold - 1] - ordered[i]).days < window_days:
            return True
    return False


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float:
    """Exact two-sided Fisher test p-value for a 2x2 table ``[[a, b], [c, d]]``."""
    if min(a, b, c, d) < 0:
        raise ValueError("contingency table counts must be non-negative")
    r1 = a + b
    r2 = c + d
    c1 = a + c
    total = r1 + r2
    if total == 0 or r1 == 0 or r2 == 0 or c1 == 0 or c1 == total:
        return 1.0
    denom = math.comb(total, c1)
    obs_num = math.comb(r1, a) * math.comb(r2, c)
    lo = max(0, c1 - r2)
    hi = min(r1, c1)
    tail_num = 0
    for x in range(lo, hi + 1):
        num = math.comb(r1, x) * math.comb(r2, c1 - x)
        if num <= obs_num:
            tail_num += num
    return min(1.0, tail_num / denom)


def check_first_week_feasibility(
    decisions: Sequence[StoredDecision],
    *,
    start: float,
    now: float,
    target_decisions: int = TARGET_DECISIONS,
    horizon_weeks: int = HORIZON_WEEKS,
) -> FirstWeekFeasibility:
    """Check whether week-1 50-minute decision volume can reach ``target_decisions`` in 12 weeks.

    Works on the P5 trial week even with ``hold_back_pairs=False`` because total 50-minute
    decision volume is unaffected by hold-back pairing (NFR-002).
    """
    if not math.isfinite(start) or not math.isfinite(now):
        raise ValueError("start and now must be finite timestamps")
    if now < start:
        raise ValueError("now cannot precede start")
    if target_decisions < 1 or horizon_weeks < 1:
        raise ValueError("target_decisions and horizon_weeks must be at least 1")
    week_end = start + 7 * SECONDS_PER_DAY
    complete = now >= week_end
    count = sum(1 for d in decisions if d.rule == "first" and start <= d.time < week_end)
    projected = count * horizon_weeks
    return FirstWeekFeasibility(
        feasible=projected >= target_decisions,
        complete_week=complete,
        decisions_in_week=count,
        projected_12_weeks=projected,
        required_per_week=target_decisions / horizon_weeks,
    )


def _window_decisions(
    decisions: Sequence[StoredDecision],
    *,
    started_at: float | None,
    horizon_days: int,
) -> tuple[list[StoredDecision], int]:
    """Return chronologically ordered ``first`` decisions inside the H1 window, plus firm count."""
    horizon_end = started_at + horizon_days * SECONDS_PER_DAY if started_at is not None else None
    first: list[StoredDecision] = []
    firm_ignored = 0
    for d in decisions:
        if started_at is not None and d.time < started_at:
            continue
        if horizon_end is not None and d.time >= horizon_end:
            continue
        if d.rule != "first":
            firm_ignored += 1
            continue
        first.append(d)
    first.sort(key=lambda d: d.time)
    return first, firm_ignored


def h1_progress(
    decisions: Sequence[StoredDecision],
    *,
    now: float,
    started_at: float | None = None,
    tz: tzinfo | None = None,
    settings: Settings | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
) -> H1Progress:
    """Check H1 readiness without computing or exposing any break rates or lift (no peeking).

    At ``horizon_days`` (12 weeks) from ``started_at``, H1 always becomes ready so it closes
    by date even if data are sparse or one-armed (D16).
    """
    if started_at is not None and not math.isfinite(started_at):
        raise ValueError("started_at must be a finite timestamp")
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    cfg = settings or Settings()

    first, _ = _window_decisions(decisions, started_at=started_at, horizon_days=horizon_days)
    if started_at is not None:
        elapsed_days = max(0.0, (now - started_at) / SECONDS_PER_DAY)
    elif first:
        elapsed_days = max(0.0, (now - first[0].time) / SECONDS_PER_DAY)
    else:
        elapsed_days = 0.0

    sent_known = 0
    held_known = 0
    unknown = 0
    pending = 0
    known_days: set[str] = set()
    for d in first:
        kind = classify_outcome(d, now=now, settings=cfg)
        if kind == "unknown":
            unknown += 1
        elif kind == "pending":
            pending += 1
        else:
            if d.status == "held back":
                held_known += 1
            else:
                sent_known += 1
            known_days.add(datetime.fromtimestamp(d.time, tz).strftime("%Y-%m-%d"))

    settled_known = sent_known + held_known
    reached_horizon = elapsed_days >= horizon_days
    if reached_horizon:
        ready = True
        reason = f"reached {horizon_days}-day (12-week) horizon"
    elif settled_known >= target_decisions:
        if sent_known == 0 or held_known == 0:
            ready = False
            reason = "both sent and held-back arms are needed before the 12-week horizon"
        elif len(known_days) < 2:
            ready = False
            reason = "at least 2 days with settled decisions are needed before 12 weeks"
        else:
            ready = True
            reason = f"reached {target_decisions} settled decisions"
    elif not first:
        ready = False
        reason = "no 50-minute decisions yet"
    else:
        ready = False
        reason = (
            f"waiting for {target_decisions} settled decisions ({settled_known} so far) "
            f"or {horizon_days} days ({elapsed_days:.1f} elapsed)"
        )

    return H1Progress(
        ready=ready,
        reason=reason,
        settled_known=settled_known,
        unknown=unknown,
        pending=pending,
        target_decisions=target_decisions,
        elapsed_days=elapsed_days,
        horizon_days=horizon_days,
        days_observed=len(known_days),
    )


def evaluate_h1(
    decisions: Sequence[StoredDecision],
    *,
    now: float,
    paused_days: Iterable[str | tuple[str, PauseKind]] = (),
    started_at: float | None = None,
    tz: tzinfo | None = None,
    settings: Settings | None = None,
    target_decisions: int = TARGET_DECISIONS,
    min_decisions: int = MIN_DECISIONS,
    min_days: int = MIN_DAYS,
    horizon_days: int = HORIZON_DAYS,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    require_ready: bool = True,
) -> LocalH1Report:
    """Evaluate H1 on ``decisions`` according to SPEC (NFR-001, NFR-002, NFR-004, D9, D16).

    Note: ``require_ready=False`` is for synthetic unit tests only; on live stores use
    ``score_h1_once`` and ``evaluate_store`` so H1 is scored once with no peeking.
    """
    if n_resamples < 200:
        raise ValueError("n_resamples must be at least 200")
    if min_decisions < 1 or min_days < 2:
        raise ValueError("min_decisions must be >= 1 and min_days must be >= 2")
    cfg = settings or Settings()

    progress = h1_progress(
        decisions,
        now=now,
        started_at=started_at,
        tz=tz,
        settings=cfg,
        target_decisions=target_decisions,
        horizon_days=horizon_days,
    )
    if require_ready and not progress.ready:
        raise H1NotReady(f"H1 is not ready to score: {progress.reason}")

    # Past the 4-week post-horizon scoring window (16 weeks from start): rows may have expired,
    # so close as "not shown" without computing from leftover rows (SPEC 0.7 / FR-016).
    if (
        started_at is not None
        and now >= started_at + (horizon_days + H1_UNSCORED_GRACE_DAYS) * SECONDS_PER_DAY
    ):
        scoped_pauses = _scope_pauses(
            paused_days,
            started_at=started_at,
            cutoff_time=None,
            horizon_days=horizon_days,
            now=now,
            tz=tz,
        )
        public = PublicH1Summary(
            outcome="not shown",
            lift_points=None,
            ci_low_points=None,
            ci_high_points=None,
            stopped_by_nfr004=any_annoyance_stop(scoped_pauses),
        )
        return LocalH1Report(
            public=public,
            raw_outcome="not shown",
            trusted=True,
            sufficient_sample=False,
            unknown_balance_p=1.0,
            sent_known=0,
            sent_breaks=0,
            sent_failed=0,
            sent_unknown=0,
            held_known=0,
            held_breaks=0,
            held_unknown=0,
            pending=0,
            firm_ignored=0,
            excess_ignored=0,
            days=0,
            elapsed_days=progress.elapsed_days,
            pairing_imbalanced_days=0,
            warnings=(
                "H1 passed the 4-week post-horizon scoring window (16 weeks from start); "
                "closed as 'not shown' without computing from remaining rows (FR-016).",
            ),
        )

    first, firm_ignored = _window_decisions(
        decisions, started_at=started_at, horizon_days=horizon_days
    )

    sent_known = 0
    sent_breaks = 0
    sent_failed = 0
    sent_unknown = 0
    held_known = 0
    held_breaks = 0
    held_unknown = 0
    pending = 0
    excess_ignored = 0
    by_day: dict[str, _DayTallies] = {}
    cutoff_time: float | None = None

    for d in first:
        if sent_known + held_known >= target_decisions:
            excess_ignored += 1
            continue
        kind = classify_outcome(d, now=now, settings=cfg)
        if kind == "pending":
            pending += 1
            continue

        day_str = datetime.fromtimestamp(d.time, tz).strftime("%Y-%m-%d")
        bucket = by_day.setdefault(day_str, _DayTallies())
        is_held = d.status == "held back"
        if is_held:
            bucket.held_all += 1
        else:
            bucket.sent_all += 1
            if d.status == "failed":
                sent_failed += 1

        if kind == "unknown":
            if is_held:
                held_unknown += 1
            else:
                sent_unknown += 1
        else:
            took_break = kind == "break"
            if is_held:
                held_known += 1
                bucket.held_known += 1
                if took_break:
                    held_breaks += 1
                    bucket.held_breaks += 1
            else:
                sent_known += 1
                bucket.sent_known += 1
                if took_break:
                    sent_breaks += 1
                    bucket.sent_breaks += 1
            if sent_known + held_known == target_decisions:
                cutoff_time = d.time

    day_clusters = [
        (b.sent_known, b.sent_breaks, b.held_known, b.held_breaks)
        for _, b in sorted(by_day.items())
        if b.sent_known > 0 or b.held_known > 0
    ]
    total_known = sent_known + held_known
    n_days = len(day_clusters)
    unknown_p = fisher_exact_two_sided(sent_unknown, sent_known, held_unknown, held_known)
    trusted = unknown_p >= UNKNOWN_BALANCE_ALPHA
    pairing_imbalanced_days = sum(1 for b in by_day.values() if abs(b.sent_all - b.held_all) > 1)

    scoped_pauses = _scope_pauses(
        paused_days,
        started_at=started_at,
        cutoff_time=cutoff_time,
        horizon_days=horizon_days,
        now=now,
        tz=tz,
    )
    stopped = any_annoyance_stop(scoped_pauses)

    warnings: list[str] = []
    if not trusted:
        warnings.append(
            f"Unknown outcomes differ significantly across arms (sent={sent_unknown}, "
            f"held_back={held_unknown}, Fisher p={unknown_p:.4f} < {UNKNOWN_BALANCE_ALPHA}): "
            "result is not trusted (NFR-001) and public outcome is held at 'not shown'."
        )
    if pairing_imbalanced_days > 0:
        warnings.append(
            f"{pairing_imbalanced_days} day(s) had |sent - held_back| > 1; verify non-H1 "
            "days (hold_back_pairs=False) preceded h1_started_at."
        )

    lift_points: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    if sent_known > 0 and held_known > 0 and n_days >= 2:
        lift_points = 100.0 * (sent_breaks / sent_known - held_breaks / held_known)
        ci = _cluster_bootstrap_ci(day_clusters, n_resamples=n_resamples, seed=seed)
        if ci is not None:
            ci_low, ci_high = ci
        else:
            lift_points = None

    sufficient_sample = (
        lift_points is not None
        and ci_low is not None
        and ci_high is not None
        and n_days >= min_days
        and total_known >= min_decisions
    )

    if lift_points is None or ci_low is None or ci_high is None:
        raw_outcome: H1Outcome = "not shown"
        warnings.append(
            f"Not enough two-arm multi-day data to estimate lift/CI ({n_days} day(s), "
            f"sent={sent_known}, held_back={held_known}): closing as 'not shown'."
        )
    else:
        if ci_low > 0.0:
            raw_outcome = "shown"
        elif ci_high < REFUTE_UPPER_POINTS:
            raw_outcome = "refuted"
        else:
            raw_outcome = "not shown"
        if not sufficient_sample:
            warnings.append(
                f"Below minimum sample for a firm verdict ({n_days}/{min_days} days, "
                f"{total_known}/{min_decisions} known decisions): outcome held at 'not shown'."
            )

    published_outcome: H1Outcome = raw_outcome if (trusted and sufficient_sample) else "not shown"
    public = PublicH1Summary(
        outcome=published_outcome,
        lift_points=lift_points,
        ci_low_points=ci_low,
        ci_high_points=ci_high,
        stopped_by_nfr004=stopped,
    )

    return LocalH1Report(
        public=public,
        raw_outcome=raw_outcome,
        trusted=trusted,
        sufficient_sample=sufficient_sample,
        unknown_balance_p=unknown_p,
        sent_known=sent_known,
        sent_breaks=sent_breaks,
        sent_failed=sent_failed,
        sent_unknown=sent_unknown,
        held_known=held_known,
        held_breaks=held_breaks,
        held_unknown=held_unknown,
        pending=pending,
        firm_ignored=firm_ignored,
        excess_ignored=excess_ignored,
        days=n_days,
        elapsed_days=progress.elapsed_days,
        pairing_imbalanced_days=pairing_imbalanced_days,
        warnings=tuple(warnings),
    )


def start_h1(directory: Path, *, now: float) -> PaceConfig:
    """Switch H1 on in ``settings.toml``: sets ``h1_active``, ``h1_started_at``, and hold-back."""
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    with locked(directory):
        config = load_config(directory)
        if config.h1_scored_at is not None:
            raise H1AlreadyScored("H1 has already been scored once (NFR-002)")
        if config.h1_active and config.h1_started_at is not None:
            raise ValueError("H1 has already been started")
        updated = PaceConfig(
            settings=dataclasses.replace(config.settings, hold_back_pairs=True),
            excluded_calendars=config.excluded_calendars,
            retention_days=config.retention_days,
            h1_active=True,
            h1_started_at=now,
            h1_scored_at=None,
        )
        save_config(directory, updated)
        return updated


def _read_store_readonly(
    directory: Path, *, since: float | None = None, until: float | None = None
) -> tuple[list[StoredDecision], list[tuple[str, PauseKind]]]:
    """Read decisions and pause days in SQLite read-only mode without touching disk."""
    assert_readable_dir(directory)
    if not directory.exists() or not has_marker(directory):
        raise ValueError("pace directory has no store to evaluate")
    db_path = directory / DB_NAME
    if db_path.is_symlink():
        raise StoreUnreadable("pace store cannot be read (symlink)")
    if not db_path.is_file():
        raise ValueError("pace store database does not exist")
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        db = sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    try:
        dec_rows = db.execute(
            "SELECT time, rule, status, delayed, active_step, breaks_today,"
            " next_break, next_break_unknown"
            " FROM decisions"
            " WHERE (? IS NULL OR time >= ?) AND (? IS NULL OR time <= ?)"
            " ORDER BY time ASC, rowid ASC",
            (since, since, until, until),
        ).fetchall()
        pause_rows = db.execute("SELECT day, kind FROM paused_days ORDER BY day ASC").fetchall()
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    finally:
        db.close()

    decisions = [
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
        for r in dec_rows
    ]
    paused: list[tuple[str, PauseKind]] = [(str(r[0]), r[1]) for r in pause_rows]
    return decisions, paused


def store_progress(
    directory: Path,
    *,
    now: float,
    tz: tzinfo | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
) -> H1Progress:
    """Read-only outcome-free H1 readiness check from a pace state directory (no peeking)."""
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    config = load_config(directory)
    if not config.h1_active or config.h1_started_at is None:
        return H1Progress(
            ready=False,
            reason="H1 has not been started (h1_active and h1_started_at are required)",
            settled_known=0,
            unknown=0,
            pending=0,
            target_decisions=target_decisions,
            elapsed_days=0.0,
            horizon_days=horizon_days,
            days_observed=0,
        )
    if not directory.exists() or not has_marker(directory) or not (directory / DB_NAME).exists():
        return h1_progress(
            (),
            now=now,
            started_at=config.h1_started_at,
            tz=tz,
            settings=config.settings,
            target_decisions=target_decisions,
            horizon_days=horizon_days,
        )
    decisions, _ = _read_store_readonly(directory, since=config.h1_started_at)
    return h1_progress(
        decisions,
        now=now,
        started_at=config.h1_started_at,
        tz=tz,
        settings=config.settings,
        target_decisions=target_decisions,
        horizon_days=horizon_days,
    )


def _read_h1_result_readonly(directory: Path) -> PublicH1Summary | None:
    """Read the single ``h1_result`` row in SQLite read-only mode without touching disk."""
    assert_readable_dir(directory)
    if not directory.exists() or not has_marker(directory):
        return None
    db_path = directory / DB_NAME
    if db_path.is_symlink():
        raise StoreUnreadable("pace store cannot be read (symlink)")
    if not db_path.is_file():
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        db = sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    try:
        has_table = (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'h1_result'"
            ).fetchone()
            is not None
        )
        if not has_table:
            return None
        row = db.execute(
            "SELECT outcome, lift_points, ci_low_points, ci_high_points, stopped_by_nfr004"
            " FROM h1_result WHERE id = 1"
        ).fetchone()
    except sqlite3.Error:
        raise StoreUnreadable("pace store cannot be read (damaged or locked)") from None
    finally:
        db.close()

    if row is None:
        return None
    return PublicH1Summary(
        outcome=row[0],
        lift_points=float(row[1]) if row[1] is not None else None,
        ci_low_points=float(row[2]) if row[2] is not None else None,
        ci_high_points=float(row[3]) if row[3] is not None else None,
        stopped_by_nfr004=bool(row[4]),
    )


def evaluate_store(directory: Path) -> PublicH1Summary:
    """Read-only replay of the stored publishable H1 summary (computes nothing, no peeking).

    Returns the single ``h1_result`` row stored by ``score_h1_once``. Refuses with
    ``H1NotScored`` before scoring, or ``H1ResultDeleted`` if ``h1_scored_at`` is set in
    ``settings.toml`` but the row was deleted (for example by ``forget``).
    """
    config = load_config(directory)
    stored = _read_h1_result_readonly(directory)
    if stored is not None:
        return stored
    if config.h1_scored_at is not None:
        raise H1ResultDeleted(
            "H1 was already scored and its stored result was deleted; H1 is not scored again"
        )
    raise H1NotScored("H1 has not been scored yet; use store_progress() or score_h1_once()")


def score_h1_once(
    directory: Path,
    *,
    now: float,
    tz: tzinfo | None = None,
    target_decisions: int = TARGET_DECISIONS,
    min_decisions: int = MIN_DECISIONS,
    min_days: int = MIN_DAYS,
    horizon_days: int = HORIZON_DAYS,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> LocalH1Report:
    """Score H1 once when ready, persist ``h1_result`` then ``h1_scored_at``, and stop hold-back.

    Refuses if H1 was never started (``h1_active`` / ``h1_started_at``), if either ``h1_result``
    or ``h1_scored_at`` is already present (crash-safe once-only scoring, NFR-002), or if
    readiness is not yet met.
    """
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    assert_readable_dir(directory)
    if not directory.exists() or not has_marker(directory):
        raise ValueError("pace directory has no store to score")
    db_path = directory / DB_NAME
    if db_path.is_symlink():
        raise StoreUnreadable("pace store cannot be read (symlink)")

    with locked(directory):
        config = load_config(directory)
        if config.h1_scored_at is not None:
            raise H1AlreadyScored("H1 has already been scored once (NFR-002)")
        if not config.h1_active or config.h1_started_at is None:
            raise H1NotStarted("H1 has not been started (h1_active and h1_started_at required)")

        with PaceStore(directory) as store:
            existing = store.load_h1_result()
            if existing is not None:
                # Repair settings if a prior run crashed between writing h1_result and settings.
                _, existing_scored_at = existing
                repaired = PaceConfig(
                    settings=dataclasses.replace(config.settings, hold_back_pairs=False),
                    excluded_calendars=config.excluded_calendars,
                    retention_days=config.retention_days,
                    h1_active=config.h1_active,
                    h1_started_at=config.h1_started_at,
                    h1_scored_at=existing_scored_at,
                )
                save_config(directory, repaired)
                raise H1AlreadyScored("H1 has already been scored once (NFR-002)")
            decisions = store.decisions(since=config.h1_started_at)
            paused_days = store.paused_days()

            report = evaluate_h1(
                decisions,
                now=now,
                paused_days=paused_days,
                started_at=config.h1_started_at,
                tz=tz,
                settings=config.settings,
                target_decisions=target_decisions,
                min_decisions=min_decisions,
                min_days=min_days,
                horizon_days=horizon_days,
                n_resamples=n_resamples,
                seed=seed,
                require_ready=True,
            )
            # Store h1_result first, then h1_scored_at in settings (SPEC 0.7): a crash between
            # the two still marks H1 as scored and preserves the publishable summary.
            store.save_h1_result(report.public, scored_at=now)

        updated_settings = dataclasses.replace(config.settings, hold_back_pairs=False)
        updated_config = PaceConfig(
            settings=updated_settings,
            excluded_calendars=config.excluded_calendars,
            retention_days=config.retention_days,
            h1_active=config.h1_active,
            h1_started_at=config.h1_started_at,
            h1_scored_at=now,
        )
        save_config(directory, updated_config)
        return report


def format_local_h1(report: LocalH1Report) -> str:
    """Format a local diagnostic report for this Mac ONLY (NEVER publish; use format_public_h1)."""
    sent_str = (
        f"{report.sent_breaks}/{report.sent_known} "
        f"({100.0 * report.sent_breaks / report.sent_known:.1f}%)"
        if report.sent_known > 0
        else "0/0"
    )
    held_str = (
        f"{report.held_breaks}/{report.held_known} "
        f"({100.0 * report.held_breaks / report.held_known:.1f}%)"
        if report.held_known > 0
        else "0/0"
    )
    lines = [
        "# Local H1 Report (THIS MAC ONLY — DO NOT PUBLISH)",
        "",
        "## Publishable summary (D9)",
        format_public_h1(report.public),
        "",
        "## Local diagnostics (private)",
        f"- Raw interval outcome: {report.raw_outcome}",
        f"- Sufficient sample (>= {MIN_DAYS} days & >= {MIN_DECISIONS} known): "
        f"{'yes' if report.sufficient_sample else 'NO'}",
        f"- Trusted (NFR-001 unknown balance): {'yes' if report.trusted else 'NO'} "
        f"(Fisher p={report.unknown_balance_p:.4f})",
        f"- Sent arm (incl. {report.sent_failed} failed): {sent_str}, "
        f"unknown={report.sent_unknown}",
        f"- Held-back arm: {held_str}, unknown={report.held_unknown}",
        f"- Pending (<15m): {report.pending}; 90m firm ignored: {report.firm_ignored}; "
        f"post-180 excess ignored: {report.excess_ignored}",
        f"- Days with settled decisions: {report.days}; elapsed days: {report.elapsed_days:.1f}",
        f"- Days with |sent - held_back| > 1: {report.pairing_imbalanced_days}",
    ]
    if report.warnings:
        lines.append("")
        lines.append("## Warnings")
        lines.extend(f"- {w}" for w in report.warnings)
    return "\n".join(lines)


def _scope_pauses(
    paused_days: Iterable[str | tuple[str, PauseKind]],
    *,
    started_at: float | None,
    cutoff_time: float | None,
    horizon_days: int,
    now: float,
    tz: tzinfo | None,
) -> list[str | tuple[str, PauseKind]]:
    start_day = (
        datetime.fromtimestamp(started_at, tz).strftime("%Y-%m-%d")
        if started_at is not None
        else None
    )
    end_ts = now
    if started_at is not None:
        end_ts = min(end_ts, started_at + horizon_days * SECONDS_PER_DAY)
    if cutoff_time is not None:
        end_ts = min(end_ts, cutoff_time)
    end_day = datetime.fromtimestamp(end_ts, tz).strftime("%Y-%m-%d")
    out: list[str | tuple[str, PauseKind]] = []
    for item in paused_days:
        day_str = item[0] if isinstance(item, tuple) else item
        if start_day is not None and day_str < start_day:
            continue
        if day_str > end_day:
            continue
        out.append(item)
    return out


def _cluster_bootstrap_ci(
    day_clusters: Sequence[tuple[int, int, int, int]],
    *,
    n_resamples: int,
    seed: int,
    alpha: float = 0.05,
) -> tuple[float, float] | None:
    rng = random.Random(seed)  # noqa: S311 - deterministic statistical bootstrap
    n_days = len(day_clusters)
    diffs: list[float] = []
    for _ in range(n_resamples):
        st = sb = ht = hb = 0
        for _ in range(n_days):
            s_k, s_b, h_k, h_b = day_clusters[rng.randrange(n_days)]
            st += s_k
            sb += s_b
            ht += h_k
            hb += h_b
        if st > 0 and ht > 0:
            diffs.append(100.0 * (sb / st - hb / ht))

    if len(diffs) < max(100, n_resamples // 2):
        return None

    diffs.sort()
    lo = _quantile(diffs, alpha / 2.0)
    hi = _quantile(diffs, 1.0 - alpha / 2.0)
    return (lo, max(lo, hi))


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    idx = q * (len(sorted_values) - 1)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (idx - lo) * (sorted_values[hi] - sorted_values[lo])


__all__ = [
    "DEFAULT_RESAMPLES",
    "DEFAULT_SEED",
    "H1_HORIZON_SECONDS",
    "HORIZON_DAYS",
    "HORIZON_WEEKS",
    "MIN_DAYS",
    "MIN_DECISIONS",
    "TARGET_DECISIONS",
    "FirstWeekFeasibility",
    "H1AlreadyScored",
    "H1NotReady",
    "H1NotScored",
    "H1NotStarted",
    "H1Progress",
    "H1ResultDeleted",
    "LocalH1Report",
    "OutcomeKind",
    "any_annoyance_stop",
    "check_first_week_feasibility",
    "classify_outcome",
    "evaluate_h1",
    "evaluate_store",
    "fisher_exact_two_sided",
    "format_local_h1",
    "h1_progress",
    "score_h1_once",
    "start_h1",
    "store_progress",
]
