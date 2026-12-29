"""Event-time evaluation, whole-week bootstrap intervals, PR-AUC, and 30/70 tuning protocol.

Key invariants:
- Labels are held in a priority queue and released to ``learner.update`` only once
  ``known_at <= current_arrived`` (strict event-time order; no future leakage).
- Settings (decay, smoothing, one temperature for the learner, and decision thresholds)
  are chosen on the first 30% of the time span only, masking any label whose ``known_at``
  falls after the split boundary.
- Each baseline tunes its own decay and smoothing independently on the first 30%.
- The last 70% of the time span is evaluated once, starting from the learned state.
"""

from __future__ import annotations

import heapq
import math
import random
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from ypka.learn.baselines import OverallRate, PerKeyRate
from ypka.learn.nb import NaiveBayes
from ypka.learn.types import DAY, WEEK, Example, Learner, Prediction, normalize_log_scores

_EPS = 1e-15


@dataclass(frozen=True, slots=True)
class ScoredPrediction:
    entity: str
    arrived: float
    outcome: str
    known_at: float
    prediction: Prediction
    log_loss: float
    brier: float


@dataclass(frozen=True, slots=True)
class ReplayResult:
    scored: tuple[ScoredPrediction, ...]
    total_examples: int
    censored: int
    mean_log_loss: float
    mean_brier: float
    per_action_counts: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class BootstrapInterval:
    """Relative log-loss reduction ``(base - model) / base`` with a 95% cluster interval."""

    estimate: float
    low: float
    high: float
    weeks: int
    resamples: int


@dataclass(frozen=True, slots=True)
class ThresholdMetrics:
    action: str
    threshold: float
    precision: float
    recall: float
    predicted_positive: int
    actual_positive: int
    true_positive: int
    coverage: float


@dataclass(frozen=True, slots=True)
class LearnerConfig:
    half_life: float | None
    group_prior: float
    class_prior: float = 1.0
    temperature: float = 1.0


@dataclass(frozen=True, slots=True)
class OverallConfig:
    half_life: float | None
    class_prior: float = 1.0


@dataclass(frozen=True, slots=True)
class KeyConfig:
    half_life: float | None
    key_prior: float
    class_prior: float = 1.0


@dataclass(frozen=True, slots=True)
class BarReport:
    split_at: float
    chosen_config: LearnerConfig
    chosen_overall_config: OverallConfig
    chosen_key_config: KeyConfig
    tune_threshold: ThresholdMetrics | None
    model: ReplayResult
    overall_baseline: ReplayResult
    key_baseline: ReplayResult
    better_baseline: Literal["overall", "key"]
    vs_better_baseline: BootstrapInterval
    test_threshold: ThresholdMetrics | None
    overall_tune_threshold: ThresholdMetrics | None
    key_tune_threshold: ThresholdMetrics | None
    better_baseline_test_threshold: ThresholdMetrics | None
    model_pr_auc: float | None
    overall_pr_auc: float | None
    key_pr_auc: float | None
    better_baseline_pr_auc: float | None
    passes_log_loss_bar: bool
    passes_threshold_bar: bool | None


_DEFAULT_HALF_LIVES: tuple[float | None, ...] = (14.0 * DAY, 30.0 * DAY, 90.0 * DAY, None)
_DEFAULT_GROUP_PRIORS: tuple[float, ...] = (1.0, 2.0, 5.0)
_DEFAULT_TEMPERATURES: tuple[float, ...] = (1.0, 1.5, 2.0, 3.0)

DEFAULT_GRID: tuple[LearnerConfig, ...] = tuple(
    LearnerConfig(half_life=hl, group_prior=gp, temperature=temp)
    for hl in _DEFAULT_HALF_LIVES
    for gp in _DEFAULT_GROUP_PRIORS
    for temp in _DEFAULT_TEMPERATURES
)

DEFAULT_OVERALL_GRID: tuple[OverallConfig, ...] = tuple(
    OverallConfig(half_life=hl, class_prior=cp)
    for hl in _DEFAULT_HALF_LIVES
    for cp in (0.5, 1.0, 2.0, 5.0)
)

DEFAULT_KEY_GRID: tuple[KeyConfig, ...] = tuple(
    KeyConfig(half_life=hl, key_prior=kp)
    for hl in _DEFAULT_HALF_LIVES
    for kp in (1.0, 2.0, 5.0, 10.0)
)


def log_loss(probabilities: Mapping[str, float], outcome: str, *, eps: float = _EPS) -> float:
    """Negative log probability assigned to the realized ``outcome``."""
    p = max(float(probabilities[outcome]), eps)
    return -math.log(p)


def brier_score(probabilities: Mapping[str, float], outcome: str) -> float:
    """Multiclass Brier score ``sum_c (p_c - 1[c == outcome])^2``."""
    return sum((float(p) - (1.0 if a == outcome else 0.0)) ** 2 for a, p in probabilities.items())


def pr_auc(scored: Sequence[ScoredPrediction], action: str) -> float:
    """Step-wise area under the precision-recall curve (average precision) for ``action``.

    Tied probabilities are grouped together so constant predictors yield exact base rate.
    Returns ``nan`` if ``action`` never occurs in ``scored``.
    """
    actual_pos = sum(1 for s in scored if s.outcome == action)
    if actual_pos == 0:
        return math.nan

    by_prob: dict[float, list[bool]] = defaultdict(list)
    for s in scored:
        by_prob[float(s.prediction.probabilities[action])].append(s.outcome == action)

    area = 0.0
    tp = 0
    pred = 0
    prev_recall = 0.0
    for prob in sorted(by_prob, reverse=True):
        labels = by_prob[prob]
        pred += len(labels)
        tp += sum(1 for is_pos in labels if is_pos)
        recall = tp / actual_pos
        precision = tp / pred
        area += (recall - prev_recall) * precision
        prev_recall = recall
    return area


def replay(
    learner: Learner,
    examples: Sequence[Example],
    *,
    score_from: float | None = None,
) -> ReplayResult:
    """Walk ``examples`` in arrival order; update only once ``known_at <= arrived``."""
    ordered = sorted(enumerate(examples), key=lambda pair: (pair[1].arrived, pair[0]))
    pending: list[tuple[float, int, Example]] = []
    scored: list[ScoredPrediction] = []
    counts: Counter[str] = Counter()
    censored = 0

    for seq, ex in ordered:
        while pending and pending[0][0] <= ex.arrived:
            known_at, _, ready = heapq.heappop(pending)
            if ready.outcome is None:
                continue
            learner.update(
                ready.entity,
                ready.groups,
                ready.outcome,
                known_at,
                exposure=ready.exposure,
            )

        pred = learner.predict(ex.entity, ex.groups, ex.arrived)
        if ex.outcome is None:
            censored += 1
            continue

        if ex.known_at is None:
            raise ValueError("labeled examples must have known_at")
        heapq.heappush(pending, (ex.known_at, seq, ex))

        if score_from is None or ex.arrived >= score_from:
            counts[ex.outcome] += 1
            scored.append(
                ScoredPrediction(
                    entity=ex.entity,
                    arrived=ex.arrived,
                    outcome=ex.outcome,
                    known_at=ex.known_at,
                    prediction=pred,
                    log_loss=log_loss(pred.probabilities, ex.outcome),
                    brier=brier_score(pred.probabilities, ex.outcome),
                )
            )

    if scored:
        mean_ll = sum(s.log_loss for s in scored) / len(scored)
        mean_br = sum(s.brier for s in scored) / len(scored)
    else:
        mean_ll = math.nan
        mean_br = math.nan

    return ReplayResult(
        scored=tuple(scored),
        total_examples=len(ordered),
        censored=censored,
        mean_log_loss=mean_ll,
        mean_brier=mean_br,
        per_action_counts=dict(counts),
    )


def week_bootstrap_improvement(
    model_scored: Sequence[ScoredPrediction],
    baseline_scored: Sequence[ScoredPrediction],
    *,
    resamples: int = 2000,
    seed: int = 0,
) -> BootstrapInterval:
    """Relative log-loss reduction with a 95% cluster bootstrap interval over whole weeks."""
    if len(model_scored) != len(baseline_scored):
        raise ValueError("model and baseline scored sequences must have the same length")
    if not model_scored:
        return BootstrapInterval(math.nan, math.nan, math.nan, weeks=0, resamples=resamples)
    if resamples < 1:
        raise ValueError("resamples must be positive")

    by_week: dict[int, list[tuple[float, float]]] = defaultdict(list)
    total_model = 0.0
    total_base = 0.0
    for m, b in zip(model_scored, baseline_scored, strict=True):
        if (m.entity, m.arrived, m.outcome) != (b.entity, b.arrived, b.outcome):
            raise ValueError("model and baseline scored predictions are not aligned")
        week_id = math.floor(m.arrived / WEEK)
        by_week[week_id].append((m.log_loss, b.log_loss))
        total_model += m.log_loss
        total_base += b.log_loss

    estimate = (total_base - total_model) / total_base if total_base > 0.0 else 0.0
    week_sums = [
        (sum(x for x, _ in pairs), sum(y for _, y in pairs)) for _, pairs in sorted(by_week.items())
    ]
    n_weeks = len(week_sums)
    rng = random.Random(seed)  # noqa: S311 - deterministic resampling for evaluation

    samples: list[float] = []
    for _ in range(resamples):
        m_sum = 0.0
        b_sum = 0.0
        for _ in range(n_weeks):
            mw, bw = week_sums[rng.randrange(n_weeks)]
            m_sum += mw
            b_sum += bw
        samples.append((b_sum - m_sum) / b_sum if b_sum > 0.0 else 0.0)

    samples.sort()
    low = _quantile(samples, 0.025)
    high = _quantile(samples, 0.975)
    return BootstrapInterval(
        estimate=estimate,
        low=low,
        high=high,
        weeks=n_weeks,
        resamples=resamples,
    )


def precision_recall_at(
    scored: Sequence[ScoredPrediction],
    action: str,
    threshold: float,
) -> ThresholdMetrics:
    """Precision, recall, and coverage when predicting ``action`` for ``p(action) >= threshold``."""
    total = len(scored)
    pred_pos = 0
    actual_pos = 0
    true_pos = 0
    for s in scored:
        is_actual = s.outcome == action
        is_pred = s.prediction.probabilities[action] >= threshold
        if is_actual:
            actual_pos += 1
        if is_pred:
            pred_pos += 1
            if is_actual:
                true_pos += 1
    precision = true_pos / pred_pos if pred_pos else 0.0
    recall = true_pos / actual_pos if actual_pos else 0.0
    coverage = pred_pos / total if total else 0.0
    return ThresholdMetrics(
        action=action,
        threshold=threshold,
        precision=precision,
        recall=recall,
        predicted_positive=pred_pos,
        actual_positive=actual_pos,
        true_positive=true_pos,
        coverage=coverage,
    )


def select_threshold(
    scored: Sequence[ScoredPrediction],
    action: str,
    *,
    min_precision: float = 0.70,
    min_recall: float = 0.30,
) -> ThresholdMetrics:
    """Choose a probability threshold on the tuning split for ``action``.

    If candidates meet both ``min_precision`` and ``min_recall``, picks the one with maximum
    safety margin above both bars. Otherwise maximizes recall among candidates meeting
    ``min_precision``, falling back to maximum F1.
    """
    if not scored:
        return ThresholdMetrics(action, 1.0, 0.0, 0.0, 0, 0, 0, 0.0)

    candidates = sorted({s.prediction.probabilities[action] for s in scored}, reverse=True)
    evaluated = [precision_recall_at(scored, action, t) for t in candidates]

    meets_both = [
        m
        for m in evaluated
        if m.predicted_positive > 0 and m.precision >= min_precision and m.recall >= min_recall
    ]
    if meets_both:
        return max(
            meets_both,
            key=lambda m: (
                min(m.precision - min_precision, m.recall - min_recall),
                _f1(m),
                m.precision,
            ),
        )

    meets_prec = [m for m in evaluated if m.predicted_positive > 0 and m.precision >= min_precision]
    if meets_prec:
        return max(meets_prec, key=lambda m: (m.recall, m.precision, -m.threshold))

    meets_rec = [m for m in evaluated if m.predicted_positive > 0 and m.recall >= min_recall]
    pool = meets_rec or evaluated
    return max(pool, key=lambda m: (_f1(m), m.precision, m.recall, m.threshold))


def ablate_groups(examples: Sequence[Example], drop: Collection[str]) -> list[Example]:
    """Return a copy of ``examples`` with the named feature groups removed."""
    dropped = frozenset(drop)
    return [
        Example(
            entity=ex.entity,
            groups={g: vals for g, vals in ex.groups.items() if g not in dropped},
            arrived=ex.arrived,
            outcome=ex.outcome,
            known_at=ex.known_at,
            exposure=ex.exposure,
        )
        for ex in examples
    ]


def group_ablation_delta(full: ReplayResult, ablated: ReplayResult) -> float:
    """Relative log-loss increase ``(ablated - full) / full`` when groups are dropped."""
    if not math.isfinite(full.mean_log_loss) or full.mean_log_loss <= 0.0:
        return math.nan
    return (ablated.mean_log_loss - full.mean_log_loss) / full.mean_log_loss


def tune_and_evaluate(
    examples: Sequence[Example],
    actions: Sequence[str],
    *,
    key_group: str,
    feature_groups: Sequence[str] | None = None,
    grid: Sequence[LearnerConfig] = DEFAULT_GRID,
    overall_grid: Sequence[OverallConfig] = DEFAULT_OVERALL_GRID,
    key_grid: Sequence[KeyConfig] = DEFAULT_KEY_GRID,
    tune_fraction: float = 0.30,
    positive_action: str | None = None,
    min_precision: float = 0.70,
    min_recall: float = 0.30,
    min_log_loss_reduction: float = 0.05,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
) -> BarReport:
    """Tune learner and each baseline independently on the first ``tune_fraction``, then test once.

    Any example whose ``known_at`` falls after ``split_at`` has its outcome masked during tuning
    so zero post-split label information influences hyperparameters or thresholds.
    """
    if not examples:
        raise ValueError("examples must not be empty")
    if positive_action is not None and positive_action not in actions:
        raise ValueError(f"positive_action {positive_action!r} not in actions {tuple(actions)}")
    if not (0.0 < tune_fraction < 1.0):
        raise ValueError("tune_fraction must lie strictly between 0 and 1")
    if not grid:
        raise ValueError("grid must not be empty")
    if not overall_grid:
        raise ValueError("overall_grid must not be empty")
    if not key_grid:
        raise ValueError("key_grid must not be empty")

    arrivals = [ex.arrived for ex in examples]
    t_min, t_max = min(arrivals), max(arrivals)
    split_at = t_min + tune_fraction * (t_max - t_min)

    tune_examples = _mask_after(examples, split_at)
    tune_score_from = _tune_warmup_cutoff(tune_examples, t_min, split_at)

    # Temperature scales only predict-time log-scores, so replay once per (half_life, priors).
    base_tune_cache: dict[tuple[float | None, float, float], ReplayResult] = {}
    best_cfg = grid[0]
    best_tune_result: ReplayResult | None = None
    for cfg in grid:
        cache_key = (cfg.half_life, cfg.group_prior, cfg.class_prior)
        base_res = base_tune_cache.get(cache_key)
        if base_res is None:
            candidate = NaiveBayes(
                actions,
                feature_groups=feature_groups,
                half_life=cfg.half_life,
                class_prior=cfg.class_prior,
                group_prior=cfg.group_prior,
                temperature=1.0,
            )
            base_res = replay(candidate, tune_examples, score_from=tune_score_from)
            base_tune_cache[cache_key] = base_res
        res = base_res if cfg.temperature == 1.0 else _rescale_result(base_res, cfg.temperature)
        if best_tune_result is None or _better_loss(
            res.mean_log_loss, best_tune_result.mean_log_loss
        ):
            best_cfg = cfg
            best_tune_result = res

    if best_tune_result is None:
        raise RuntimeError("tuning grid produced no result")

    best_overall_cfg = overall_grid[0]
    best_overall_tune: ReplayResult | None = None
    for ocfg in overall_grid:
        res = replay(
            OverallRate(actions, half_life=ocfg.half_life, class_prior=ocfg.class_prior),
            tune_examples,
            score_from=tune_score_from,
        )
        if best_overall_tune is None or _better_loss(
            res.mean_log_loss, best_overall_tune.mean_log_loss
        ):
            best_overall_cfg = ocfg
            best_overall_tune = res

    best_key_cfg = key_grid[0]
    best_key_tune: ReplayResult | None = None
    for kcfg in key_grid:
        res = replay(
            PerKeyRate(
                actions,
                key_group=key_group,
                half_life=kcfg.half_life,
                class_prior=kcfg.class_prior,
                key_prior=kcfg.key_prior,
            ),
            tune_examples,
            score_from=tune_score_from,
        )
        if best_key_tune is None or _better_loss(res.mean_log_loss, best_key_tune.mean_log_loss):
            best_key_cfg = kcfg
            best_key_tune = res

    if best_overall_tune is None or best_key_tune is None:
        raise RuntimeError("baseline tuning produced no result")

    model_result = replay(
        NaiveBayes(
            actions,
            feature_groups=feature_groups,
            half_life=best_cfg.half_life,
            class_prior=best_cfg.class_prior,
            group_prior=best_cfg.group_prior,
            temperature=best_cfg.temperature,
        ),
        examples,
        score_from=split_at,
    )
    overall_result = replay(
        OverallRate(
            actions,
            half_life=best_overall_cfg.half_life,
            class_prior=best_overall_cfg.class_prior,
        ),
        examples,
        score_from=split_at,
    )
    key_result = replay(
        PerKeyRate(
            actions,
            key_group=key_group,
            half_life=best_key_cfg.half_life,
            class_prior=best_key_cfg.class_prior,
            key_prior=best_key_cfg.key_prior,
        ),
        examples,
        score_from=split_at,
    )

    if _better_loss(key_result.mean_log_loss, overall_result.mean_log_loss):
        better_name: Literal["overall", "key"] = "key"
        better_test_result = key_result
    else:
        better_name = "overall"
        better_test_result = overall_result

    interval = week_bootstrap_improvement(
        model_result.scored,
        better_test_result.scored,
        resamples=bootstrap_resamples,
        seed=seed,
    )
    passes_ll = (
        math.isfinite(interval.estimate)
        and interval.estimate >= min_log_loss_reduction
        and math.isfinite(interval.low)
        and interval.low > 0.0
    )

    if positive_action is not None:
        tune_threshold = select_threshold(
            best_tune_result.scored,
            positive_action,
            min_precision=min_precision,
            min_recall=min_recall,
        )
        test_threshold = precision_recall_at(
            model_result.scored, positive_action, tune_threshold.threshold
        )
        overall_tune_thr = select_threshold(
            best_overall_tune.scored,
            positive_action,
            min_precision=min_precision,
            min_recall=min_recall,
        )
        key_tune_thr = select_threshold(
            best_key_tune.scored,
            positive_action,
            min_precision=min_precision,
            min_recall=min_recall,
        )
        better_base_thr = key_tune_thr if better_name == "key" else overall_tune_thr
        better_base_test_thr = precision_recall_at(
            better_test_result.scored, positive_action, better_base_thr.threshold
        )
        model_auc = pr_auc(model_result.scored, positive_action)
        overall_auc = pr_auc(overall_result.scored, positive_action)
        key_auc = pr_auc(key_result.scored, positive_action)
        better_auc = key_auc if better_name == "key" else overall_auc
        passes_thr: bool | None = (
            test_threshold.precision >= min_precision and test_threshold.recall >= min_recall
        )
    else:
        tune_threshold = None
        test_threshold = None
        overall_tune_thr = None
        key_tune_thr = None
        better_base_test_thr = None
        model_auc = None
        overall_auc = None
        key_auc = None
        better_auc = None
        passes_thr = None

    return BarReport(
        split_at=split_at,
        chosen_config=best_cfg,
        chosen_overall_config=best_overall_cfg,
        chosen_key_config=best_key_cfg,
        tune_threshold=tune_threshold,
        model=model_result,
        overall_baseline=overall_result,
        key_baseline=key_result,
        better_baseline=better_name,
        vs_better_baseline=interval,
        test_threshold=test_threshold,
        overall_tune_threshold=overall_tune_thr,
        key_tune_threshold=key_tune_thr,
        better_baseline_test_threshold=better_base_test_thr,
        model_pr_auc=model_auc,
        overall_pr_auc=overall_auc,
        key_pr_auc=key_auc,
        better_baseline_pr_auc=better_auc,
        passes_log_loss_bar=passes_ll,
        passes_threshold_bar=passes_thr,
    )


def _rescale_result(base: ReplayResult, temperature: float) -> ReplayResult:
    """Rescale temperature=1.0 scored predictions without re-running event-time replay."""
    inv_t = 1.0 / temperature
    rescaled: list[ScoredPrediction] = []
    for s in base.scored:
        actions = tuple(s.prediction.probabilities)
        scaled_logits = [
            math.log(max(s.prediction.probabilities[a], _EPS)) * inv_t for a in actions
        ]
        probs_list = normalize_log_scores(scaled_logits)
        probs = dict(zip(actions, probs_list, strict=True))
        pred = Prediction(
            probabilities=probs,
            margin=s.prediction.margin * inv_t,
            evidence=s.prediction.evidence,
            contributions={g: v * inv_t for g, v in s.prediction.contributions.items()},
        )
        rescaled.append(
            ScoredPrediction(
                entity=s.entity,
                arrived=s.arrived,
                outcome=s.outcome,
                known_at=s.known_at,
                prediction=pred,
                log_loss=log_loss(probs, s.outcome),
                brier=brier_score(probs, s.outcome),
            )
        )
    if rescaled:
        mean_ll = sum(s.log_loss for s in rescaled) / len(rescaled)
        mean_br = sum(s.brier for s in rescaled) / len(rescaled)
    else:
        mean_ll = math.nan
        mean_br = math.nan
    return ReplayResult(
        scored=tuple(rescaled),
        total_examples=base.total_examples,
        censored=base.censored,
        mean_log_loss=mean_ll,
        mean_brier=mean_br,
        per_action_counts=base.per_action_counts,
    )


def _tune_warmup_cutoff(
    tune_examples: Sequence[Example],
    t_min: float,
    split_at: float,
) -> float | None:
    """Skip initial ``max(known_at - arrived)`` burn-in inside the tuning split."""
    delays = [
        ex.known_at - ex.arrived
        for ex in tune_examples
        if ex.outcome is not None and ex.known_at is not None
    ]
    if not delays:
        return None
    max_delay = max(delays)
    if max_delay <= 0.0:
        return None
    cutoff = t_min + max_delay
    post_warmup = sum(1 for ex in tune_examples if ex.outcome is not None and ex.arrived >= cutoff)
    if post_warmup < 2 or cutoff >= split_at:
        return None
    return cutoff


def _mask_after(examples: Sequence[Example], split_at: float) -> list[Example]:
    """Keep only arrivals before ``split_at`` and mask any label known after ``split_at``."""
    out: list[Example] = []
    for ex in examples:
        if ex.arrived >= split_at:
            continue
        if ex.outcome is not None and ex.known_at is not None and ex.known_at > split_at:
            out.append(
                Example(
                    entity=ex.entity,
                    groups=ex.groups,
                    arrived=ex.arrived,
                    outcome=None,
                    known_at=None,
                    exposure=ex.exposure,
                )
            )
        else:
            out.append(ex)
    return out


def _better_loss(candidate: float, current: float) -> bool:
    if math.isnan(candidate):
        return False
    if math.isnan(current):
        return True
    return candidate < current


def _f1(m: ThresholdMetrics) -> float:
    denom = m.precision + m.recall
    return (2.0 * m.precision * m.recall / denom) if denom > 0.0 else 0.0


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac
