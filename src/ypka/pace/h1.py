"""H1 statistical test evaluator for pace (NFR-001, NFR-002, NFR-004, D9).

Pre-registered evaluation of whether 50-minute break nudges raise the share of breaks begun
within 10 minutes compared with randomly held-back decisions:
- ``sent`` and ``failed`` count together as the ``sent`` arm (intention-to-treat, D13).
- 90-minute ``firm`` nudges are never held back and are excluded from H1.
- A break counts if it completes after the decision and began no later than 10 minutes after it,
  including breaks whose last input came just before the nudge (NFR-001).
- Unsettled decisions (< 15 minutes old with no break yet) are held out as pending.
- Unknown-gap decisions (``next_break_unknown``) are excluded and compared across arms on this
  Mac only via an exact two-sided Fisher test; significant imbalance marks the result untrusted
  and prevents publishing ``shown`` or ``refuted``.
- Unpaired trailing decisions of a day are kept; the estimand is the overall ``sent`` break
  share minus the overall ``held back`` break share, with a 95% confidence interval from
  resampling whole local calendar days (NFR-002).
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

from ypka.pace.config import PaceConfig, assert_readable_dir, has_marker, load_config, save_config
from ypka.pace.public import H1Outcome, PublicH1Summary, format_public_h1
from ypka.pace.store import (
    ANNOYANCE_THRESHOLD_DAYS,
    ANNOYANCE_WINDOW_DAYS,
    DB_NAME,
    SECONDS_PER_DAY,
    PaceStore,
    PauseKind,
    StoredDecision,
    StoreUnreadable,
    locked,
)
from ypka.pace.types import Settings

TARGET_DECISIONS = 180
HORIZON_WEEKS = 12
HORIZON_DAYS = HORIZON_WEEKS * 7
REFUTE_UPPER_POINTS = 10.0
UNKNOWN_BALANCE_ALPHA = 0.05
DEFAULT_RESAMPLES = 10_000
DEFAULT_SEED = 20261230

OutcomeKind = Literal["break", "no_break", "unknown", "pending"]


class H1NotReady(ValueError):
    """Raised when H1 is scored before 180 settled decisions and before 12 weeks (NFR-002)."""


class H1AlreadyScored(ValueError):
    """Raised when attempting to score H1 a second time after ``h1_scored_at`` is set."""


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

    Only ``report.public`` may leave this Mac.
    """

    public: PublicH1Summary
    raw_outcome: H1Outcome
    trusted: bool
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
    now: float | None = None,
    settings: Settings | None = None,
) -> OutcomeKind:
    """Classify one decision's break outcome under NFR-001."""
    if now is not None and not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    cfg = settings or Settings()
    window_s = cfg.outcome_window_minutes * 60.0
    settle_s = (cfg.outcome_window_minutes + cfg.break_minutes) * 60.0

    if decision.next_break_unknown:
        return "unknown"
    if decision.next_break is not None:
        return "break" if decision.next_break <= decision.time + window_s else "no_break"
    if now is not None and now < decision.time + settle_s:
        return "pending"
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


def h1_progress(
    decisions: Sequence[StoredDecision],
    *,
    since: float | None = None,
    now: float | None = None,
    tz: tzinfo | None = None,
    settings: Settings | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
) -> H1Progress:
    """Check H1 readiness without computing or exposing any break rates or lift (no peeking)."""
    if since is not None and not math.isfinite(since):
        raise ValueError("since must be a finite timestamp")
    if now is not None and not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    cfg = settings or Settings()
    first = [d for d in decisions if d.rule == "first" and (since is None or d.time >= since)]
    if not first:
        return H1Progress(
            ready=False,
            reason="no 50-minute decisions yet",
            settled_known=0,
            unknown=0,
            pending=0,
            target_decisions=target_decisions,
            elapsed_days=0.0,
            horizon_days=horizon_days,
            days_observed=0,
        )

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
    earliest = min(d.time for d in first)
    ref_now = now if now is not None else max(d.time for d in first)
    elapsed_days = max(0.0, (ref_now - earliest) / SECONDS_PER_DAY)

    if sent_known == 0 or held_known == 0:
        ready = False
        reason = "both sent and held-back arms are needed before scoring"
    elif len(known_days) < 2:
        ready = False
        reason = "at least 2 days with settled decisions are needed for day-cluster resampling"
    elif settled_known >= target_decisions:
        ready = True
        reason = f"reached {target_decisions} settled decisions"
    elif elapsed_days >= horizon_days:
        ready = True
        reason = f"reached {horizon_days}-day (12-week) horizon"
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
    paused_days: Iterable[str | tuple[str, PauseKind]] = (),
    since: float | None = None,
    now: float | None = None,
    tz: tzinfo | None = None,
    settings: Settings | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    require_ready: bool = True,
) -> LocalH1Report:
    """Evaluate H1 on ``decisions`` according to SPEC 0.5 (NFR-001, NFR-002, NFR-004, D9)."""
    if n_resamples < 200:
        raise ValueError("n_resamples must be at least 200")
    cfg = settings or Settings()

    progress = h1_progress(
        decisions,
        since=since,
        now=now,
        tz=tz,
        settings=cfg,
        target_decisions=target_decisions,
        horizon_days=horizon_days,
    )
    if require_ready and not progress.ready:
        raise H1NotReady(f"H1 is not ready to score: {progress.reason}")

    firm_ignored = 0
    sent_known = 0
    sent_breaks = 0
    sent_failed = 0
    sent_unknown = 0
    held_known = 0
    held_breaks = 0
    held_unknown = 0
    pending = 0
    by_day: dict[str, _DayTallies] = {}

    for d in decisions:
        if since is not None and d.time < since:
            continue
        if d.rule != "first":
            firm_ignored += 1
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

        kind = classify_outcome(d, now=now, settings=cfg)
        if kind == "unknown":
            if is_held:
                held_unknown += 1
            else:
                sent_unknown += 1
        elif kind == "pending":
            pending += 1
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

    if sent_known == 0 or held_known == 0:
        raise ValueError("both sent and held-back arms need at least one settled decision")

    day_clusters = [
        (b.sent_known, b.sent_breaks, b.held_known, b.held_breaks)
        for _, b in sorted(by_day.items())
        if b.sent_known > 0 or b.held_known > 0
    ]
    if len(day_clusters) < 2:
        raise ValueError("at least 2 days with settled decisions are needed for resampling")

    lift_points = 100.0 * (sent_breaks / sent_known - held_breaks / held_known)
    ci_low, ci_high = _cluster_bootstrap_ci(day_clusters, n_resamples=n_resamples, seed=seed)

    raw_outcome: H1Outcome
    if ci_low > 0.0:
        raw_outcome = "shown"
    elif ci_high < REFUTE_UPPER_POINTS:
        raw_outcome = "refuted"
    else:
        raw_outcome = "not shown"

    unknown_p = fisher_exact_two_sided(sent_unknown, sent_known, held_unknown, held_known)
    trusted = unknown_p >= UNKNOWN_BALANCE_ALPHA
    pairing_imbalanced_days = sum(1 for b in by_day.values() if abs(b.sent_all - b.held_all) > 1)

    warnings: list[str] = []
    if not trusted:
        warnings.append(
            f"Unknown outcomes differ significantly across arms (sent={sent_unknown}, "
            f"held_back={held_unknown}, Fisher p={unknown_p:.4f} < {UNKNOWN_BALANCE_ALPHA}): "
            "result is not trusted (NFR-001) and public outcome is held at 'not shown'."
        )
    if pairing_imbalanced_days > 0:
        warnings.append(
            f"{pairing_imbalanced_days} day(s) had |sent - held_back| > 1; check that non-H1 "
            "days (hold_back_pairs=False) were excluded via since=."
        )

    published_outcome: H1Outcome = raw_outcome if trusted else "not shown"
    if since is not None:
        since_day = datetime.fromtimestamp(since, tz).strftime("%Y-%m-%d")
        scoped_pauses = [
            p for p in paused_days if (p[0] if isinstance(p, tuple) else p) >= since_day
        ]
    else:
        scoped_pauses = list(paused_days)
    stopped = any_annoyance_stop(scoped_pauses)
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
        days=len(day_clusters),
        elapsed_days=progress.elapsed_days,
        pairing_imbalanced_days=pairing_imbalanced_days,
        warnings=tuple(warnings),
    )


def _read_store_readonly(
    directory: Path, *, since: float | None = None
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
        if since is None:
            dec_rows = db.execute(
                "SELECT time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown"
                " FROM decisions ORDER BY time ASC, rowid ASC"
            ).fetchall()
        else:
            dec_rows = db.execute(
                "SELECT time, rule, status, delayed, active_step, breaks_today,"
                " next_break, next_break_unknown"
                " FROM decisions WHERE time >= ? ORDER BY time ASC, rowid ASC",
                (since,),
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
    since: float | None = None,
    now: float | None = None,
    tz: tzinfo | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
) -> H1Progress:
    """Read-only outcome-free H1 readiness check from a pace state directory (no peeking)."""
    config = load_config(directory)
    if not directory.exists() or not has_marker(directory) or not (directory / DB_NAME).exists():
        return h1_progress(
            (),
            since=since,
            now=now,
            tz=tz,
            settings=config.settings,
            target_decisions=target_decisions,
            horizon_days=horizon_days,
        )
    decisions, _ = _read_store_readonly(directory, since=since)
    return h1_progress(
        decisions,
        since=since,
        now=now,
        tz=tz,
        settings=config.settings,
        target_decisions=target_decisions,
        horizon_days=horizon_days,
    )


def evaluate_store(
    directory: Path,
    *,
    since: float | None = None,
    now: float | None = None,
    tz: tzinfo | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
    require_ready: bool = True,
) -> LocalH1Report:
    """Read-only H1 evaluation from a pace state directory (never modifies files or modes)."""
    config = load_config(directory)
    decisions, paused_days = _read_store_readonly(directory, since=since)

    return evaluate_h1(
        decisions,
        paused_days=paused_days,
        since=since,
        now=now,
        tz=tz,
        settings=config.settings,
        target_decisions=target_decisions,
        horizon_days=horizon_days,
        n_resamples=n_resamples,
        seed=seed,
        require_ready=require_ready,
    )


def score_h1_once(
    directory: Path,
    *,
    now: float,
    since: float | None = None,
    tz: tzinfo | None = None,
    target_decisions: int = TARGET_DECISIONS,
    horizon_days: int = HORIZON_DAYS,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> LocalH1Report:
    """Score H1 once when ready, record ``h1_scored_at``, and stop holding back nudges.

    Refuses if ``h1_scored_at`` is already set (NFR-002) or if readiness is not yet met.
    Setting ``h1_scored_at`` starts FR-016's 14-day post-scoring retention window.
    """
    if not math.isfinite(now):
        raise ValueError("now must be a finite timestamp")
    assert_readable_dir(directory)
    if not directory.exists() or not has_marker(directory):
        raise ValueError("pace directory has no store to score")
    db_path = directory / DB_NAME
    if not db_path.is_file() or db_path.is_symlink():
        raise ValueError("pace store database does not exist")

    with locked(directory):
        config = load_config(directory)
        if config.h1_scored_at is not None:
            raise H1AlreadyScored("H1 has already been scored once (NFR-002)")
        with PaceStore(directory) as store:
            decisions = store.decisions(since=since)
            paused_days = store.paused_days()

        report = evaluate_h1(
            decisions,
            paused_days=paused_days,
            since=since,
            now=now,
            tz=tz,
            settings=config.settings,
            target_decisions=target_decisions,
            horizon_days=horizon_days,
            n_resamples=n_resamples,
            seed=seed,
            require_ready=True,
        )
        updated_settings = dataclasses.replace(config.settings, hold_back_pairs=False)
        updated_config = PaceConfig(
            settings=updated_settings,
            excluded_calendars=config.excluded_calendars,
            retention_days=config.retention_days,
            h1_active=config.h1_active,
            h1_scored_at=now,
        )
        save_config(directory, updated_config)
        return report


def format_local_h1(report: LocalH1Report) -> str:
    """Format a local diagnostic report for this Mac ONLY (NEVER publish; use format_public_h1)."""
    sent_pct = 100.0 * report.sent_breaks / report.sent_known
    held_pct = 100.0 * report.held_breaks / report.held_known
    lines = [
        "# Local H1 Report (THIS MAC ONLY — DO NOT PUBLISH)",
        "",
        "## Publishable summary (D9)",
        format_public_h1(report.public),
        "",
        "## Local diagnostics (private)",
        f"- Raw interval outcome: {report.raw_outcome}",
        f"- Trusted (NFR-001 unknown balance): {'yes' if report.trusted else 'NO'} "
        f"(Fisher p={report.unknown_balance_p:.4f})",
        f"- Sent arm (incl. {report.sent_failed} failed): "
        f"{report.sent_breaks}/{report.sent_known} ({sent_pct:.1f}%), "
        f"unknown={report.sent_unknown}",
        f"- Held-back arm: {report.held_breaks}/{report.held_known} ({held_pct:.1f}%), "
        f"unknown={report.held_unknown}",
        f"- Pending (<15m): {report.pending}; 90m firm ignored: {report.firm_ignored}",
        f"- Days with settled decisions: {report.days}; elapsed days: {report.elapsed_days:.1f}",
        f"- Days with |sent - held_back| > 1: {report.pairing_imbalanced_days}",
    ]
    if report.warnings:
        lines.append("")
        lines.append("## Warnings")
        lines.extend(f"- {w}" for w in report.warnings)
    return "\n".join(lines)


def _cluster_bootstrap_ci(
    day_clusters: Sequence[tuple[int, int, int, int]],
    *,
    n_resamples: int,
    seed: int,
    alpha: float = 0.05,
) -> tuple[float, float]:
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
        raise ValueError("too few valid day-cluster bootstrap resamples")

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
