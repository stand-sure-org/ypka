"""Event-time evaluation, whole-week bootstrap intervals, PR-AUC, and 30/70 tuning protocol.

Key invariants:
- Labels are held in a priority queue and released to ``learner.update`` only once
  ``known_at <= current_arrived`` (strict event-time order; no future leakage).
- Settings (decay, smoothing, one evidence-only temperature for the learner, and decision
  thresholds) are chosen on the first 30% of the time span only, masking any label whose
  ``known_at`` falls after the split boundary and scoring only arrivals whose full horizon
  settled inside the tuning span.
- Each baseline tunes its own decay and smoothing independently on the first 30%.
- The last 70% of the time span is evaluated once, starting from the learned state.
- Note: when positive outcomes become known sooner than negative horizon outcomes, every
  decayed rate runs slightly high at any moment; this hits learner and baselines alike.
"""

from __future__ import annotations

import heapq
import json
import math
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ypka.learn.baselines import OverallRate, PerKeyRate
from ypka.learn.nb import NaiveBayes
from ypka.learn.types import (
    DAY,
    WEEK,
    Example,
    Learner,
    Prediction,
    validate_actions,
    validate_half_life,
    validate_positive,
)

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
class TunedThreshold:
    """Count-free threshold summary recorded during tuning (safe to serialize)."""

    action: str
    threshold: float
    precision: float
    recall: float
    coverage: float
    met_bar: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "threshold": self.threshold,
            "precision": self.precision,
            "recall": self.recall,
            "coverage": self.coverage,
            "met_bar": self.met_bar,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TunedThreshold:
        if not isinstance(data, Mapping):
            raise ValueError("threshold entry must be a mapping")
        action = _require(data, "action")
        if not isinstance(action, str) or not action:
            raise ValueError("threshold action must be a non-empty string")
        met_bar = _require(data, "met_bar")
        if not isinstance(met_bar, bool):
            raise ValueError("met_bar must be a bool")
        return cls(
            action=action,
            threshold=_unit_float(_require(data, "threshold"), "threshold"),
            precision=_unit_float(_require(data, "precision"), "precision"),
            recall=_unit_float(_require(data, "recall"), "recall"),
            coverage=_unit_float(_require(data, "coverage"), "coverage"),
            met_bar=met_bar,
        )


@dataclass(frozen=True, slots=True)
class LearnerConfig:
    half_life: float | None
    group_prior: float
    class_prior: float = 1.0
    temperature: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "half_life": self.half_life,
            "group_prior": self.group_prior,
            "class_prior": self.class_prior,
            "temperature": self.temperature,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LearnerConfig:
        if not isinstance(data, Mapping):
            raise ValueError("learner config must be a mapping")
        return cls(
            half_life=_opt_half_life(_require(data, "half_life")),
            group_prior=validate_positive(
                _finite_float(_require(data, "group_prior"), "group_prior"), "group_prior"
            ),
            class_prior=validate_positive(
                _finite_float(_require(data, "class_prior"), "class_prior"), "class_prior"
            ),
            temperature=validate_positive(
                _finite_float(_require(data, "temperature"), "temperature"), "temperature"
            ),
        )


@dataclass(frozen=True, slots=True)
class OverallConfig:
    half_life: float | None
    class_prior: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "half_life": self.half_life,
            "class_prior": self.class_prior,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OverallConfig:
        if not isinstance(data, Mapping):
            raise ValueError("overall config must be a mapping")
        return cls(
            half_life=_opt_half_life(_require(data, "half_life")),
            class_prior=validate_positive(
                _finite_float(_require(data, "class_prior"), "class_prior"), "class_prior"
            ),
        )


@dataclass(frozen=True, slots=True)
class KeyConfig:
    half_life: float | None
    key_prior: float
    class_prior: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "half_life": self.half_life,
            "key_prior": self.key_prior,
            "class_prior": self.class_prior,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KeyConfig:
        if not isinstance(data, Mapping):
            raise ValueError("key config must be a mapping")
        return cls(
            half_life=_opt_half_life(_require(data, "half_life")),
            key_prior=validate_positive(
                _finite_float(_require(data, "key_prior"), "key_prior"), "key_prior"
            ),
            class_prior=validate_positive(
                _finite_float(_require(data, "class_prior"), "class_prior"), "class_prior"
            ),
        )


@dataclass(frozen=True, slots=True)
class Settings:
    """Frozen, JSON-serializable tuning artifact (no example counts).

    Note: ``key_group`` is not required to appear in ``feature_groups`` because ablation runs
    (e.g., dropping the primary key group) legitimately keep ``PerKeyRate`` anchored on
    ``key_group`` while omitting it from ``feature_groups``.
    """

    split_at: float
    actions: tuple[str, ...]
    key_group: str
    feature_groups: tuple[str, ...]
    learner: LearnerConfig
    overall: OverallConfig
    key: KeyConfig
    positive_action: str | None = None
    min_precision: float = 0.70
    min_recall: float = 0.30
    min_log_loss_reduction: float = 0.05
    tune_threshold: TunedThreshold | None = None
    overall_tune_threshold: TunedThreshold | None = None
    key_tune_threshold: TunedThreshold | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "split_at": self.split_at,
            "actions": list(self.actions),
            "key_group": self.key_group,
            "feature_groups": list(self.feature_groups),
            "learner": self.learner.to_dict(),
            "overall": self.overall.to_dict(),
            "key": self.key.to_dict(),
            "positive_action": self.positive_action,
            "min_precision": self.min_precision,
            "min_recall": self.min_recall,
            "min_log_loss_reduction": self.min_log_loss_reduction,
            "tune_threshold": (
                self.tune_threshold.to_dict() if self.tune_threshold is not None else None
            ),
            "overall_tune_threshold": (
                self.overall_tune_threshold.to_dict()
                if self.overall_tune_threshold is not None
                else None
            ),
            "key_tune_threshold": (
                self.key_tune_threshold.to_dict() if self.key_tune_threshold is not None else None
            ),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Settings:
        if not isinstance(data, Mapping):
            raise ValueError("settings must be a mapping")
        raw_actions = _require(data, "actions")
        if not isinstance(raw_actions, list | tuple):
            raise ValueError("actions must be a sequence of strings")
        actions = validate_actions(raw_actions)
        key_group = _require(data, "key_group")
        if not isinstance(key_group, str) or not key_group:
            raise ValueError("key_group must be a non-empty string")
        raw_groups = _require(data, "feature_groups")
        if (
            not isinstance(raw_groups, list | tuple)
            or not raw_groups
            or not all(isinstance(g, str) and g for g in raw_groups)
        ):
            raise ValueError("feature_groups must be a non-empty sequence of non-empty strings")
        positive_action = _require(data, "positive_action")
        if positive_action is not None and (
            not isinstance(positive_action, str) or positive_action not in actions
        ):
            raise ValueError(f"positive_action {positive_action!r} not in actions")

        raw_tune_thr = _require(data, "tune_threshold")
        raw_overall_thr = _require(data, "overall_tune_threshold")
        raw_key_thr = _require(data, "key_tune_threshold")
        tune_thr = TunedThreshold.from_dict(raw_tune_thr) if raw_tune_thr is not None else None
        overall_thr = (
            TunedThreshold.from_dict(raw_overall_thr) if raw_overall_thr is not None else None
        )
        key_thr = TunedThreshold.from_dict(raw_key_thr) if raw_key_thr is not None else None
        thresholds = (tune_thr, overall_thr, key_thr)
        if positive_action is not None:
            if any(t is None for t in thresholds):
                raise ValueError("settings with positive_action must include all tuned thresholds")
            if any(t is not None and t.action != positive_action for t in thresholds):
                raise ValueError("threshold action must match positive_action")
        elif any(t is not None for t in thresholds):
            raise ValueError("thresholds must be null when positive_action is null")

        return cls(
            split_at=_finite_float(_require(data, "split_at"), "split_at"),
            actions=actions,
            key_group=key_group,
            feature_groups=tuple(dict.fromkeys(raw_groups)),
            learner=LearnerConfig.from_dict(_require(data, "learner")),
            overall=OverallConfig.from_dict(_require(data, "overall")),
            key=KeyConfig.from_dict(_require(data, "key")),
            positive_action=positive_action,
            min_precision=_unit_float(_require(data, "min_precision"), "min_precision"),
            min_recall=_unit_float(_require(data, "min_recall"), "min_recall"),
            min_log_loss_reduction=_unit_float(
                _require(data, "min_log_loss_reduction"), "min_log_loss_reduction"
            ),
            tune_threshold=tune_thr,
            overall_tune_threshold=overall_thr,
            key_tune_threshold=key_thr,
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)

    @classmethod
    def from_json(cls, text: str) -> Settings:
        doc = json.loads(text)
        if not isinstance(doc, Mapping):
            raise ValueError("settings JSON must decode to an object")
        return cls.from_dict(doc)


@dataclass(frozen=True, slots=True)
class SliceReport:
    """Evaluation summary for one caller-defined slice of scored predictions."""

    slice_key: str
    count: int
    model_log_loss: float
    baseline_log_loss: float
    model_brier: float
    baseline_brier: float
    improvement: BootstrapInterval
    model_pr_auc: float | None = None
    baseline_pr_auc: float | None = None
    model_threshold: ThresholdMetrics | None = None
    baseline_threshold: ThresholdMetrics | None = None


@dataclass(frozen=True, slots=True)
class BarReport:
    split_at: float
    chosen_config: LearnerConfig
    chosen_overall_config: OverallConfig
    chosen_key_config: KeyConfig
    tune_threshold: TunedThreshold | None
    model: ReplayResult
    overall_baseline: ReplayResult
    key_baseline: ReplayResult
    better_baseline: Literal["overall", "key"]
    vs_better_baseline: BootstrapInterval
    test_threshold: ThresholdMetrics | None
    overall_tune_threshold: TunedThreshold | None
    key_tune_threshold: TunedThreshold | None
    better_baseline_test_threshold: ThresholdMetrics | None
    model_pr_auc: float | None
    overall_pr_auc: float | None
    key_pr_auc: float | None
    better_baseline_pr_auc: float | None
    passes_log_loss_bar: bool
    passes_threshold_bar: bool | None


@dataclass(frozen=True, slots=True)
class _RecordedParts:
    entity: str
    arrived: float
    outcome: str
    known_at: float
    n_c: tuple[float, ...]
    log_pi: tuple[float, ...]
    raw_evidence: tuple[float, ...]
    group_ll: Mapping[str, tuple[float, ...]]


@dataclass(frozen=True, slots=True)
class _CachedReplay:
    nb: NaiveBayes
    parts: tuple[_RecordedParts, ...]
    total_examples: int
    censored: int
    per_action_counts: Mapping[str, int]


_DEFAULT_HALF_LIVES: tuple[float | None, ...] = (14.0 * DAY, 30.0 * DAY, 90.0 * DAY, None)
_DEFAULT_GROUP_PRIORS: tuple[float, ...] = (1.0, 2.0, 5.0)
_DEFAULT_TEMPERATURES: tuple[float, ...] = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0)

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
    score_until: float | None = None,
) -> ReplayResult:
    """Walk ``examples`` in arrival order; update only once ``known_at <= arrived``.

    Only examples with ``arrived >= score_from`` (if given) and ``arrived < score_until``
    (if given) are included in ``scored``; all labeled examples still update the learner once
    their ``known_at`` is reached. Same-timestamp arrivals break ties deterministically by
    ``entity`` then input index.
    """
    ordered = sorted(
        enumerate(examples), key=lambda pair: (pair[1].arrived, pair[1].entity, pair[0])
    )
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

        if _in_score_window(ex.arrived, score_from, score_until):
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

    return _build_replay_result(scored, len(ordered), censored, counts)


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
    """Choose a probability threshold on the tuning split for ``action`` in ``O(N log N)``.

    If candidates meet both ``min_precision`` and ``min_recall``, picks the one with maximum
    safety margin above both bars. Otherwise maximizes recall among candidates meeting
    ``min_precision``, falling back to maximum F1.
    """
    total = len(scored)
    if total == 0:
        return ThresholdMetrics(action, 1.0, 0.0, 0.0, 0, 0, 0, 0.0)

    by_prob: dict[float, list[bool]] = defaultdict(list)
    actual_pos = 0
    for s in scored:
        is_pos = s.outcome == action
        if is_pos:
            actual_pos += 1
        by_prob[float(s.prediction.probabilities[action])].append(is_pos)

    evaluated: list[ThresholdMetrics] = []
    pred_pos = 0
    true_pos = 0
    for threshold in sorted(by_prob, reverse=True):
        labels = by_prob[threshold]
        pred_pos += len(labels)
        true_pos += sum(1 for is_pos in labels if is_pos)
        precision = true_pos / pred_pos if pred_pos else 0.0
        recall = true_pos / actual_pos if actual_pos else 0.0
        evaluated.append(
            ThresholdMetrics(
                action=action,
                threshold=threshold,
                precision=precision,
                recall=recall,
                predicted_positive=pred_pos,
                actual_positive=actual_pos,
                true_positive=true_pos,
                coverage=pred_pos / total,
            )
        )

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
    """Return a copy of ``examples`` with the named feature groups removed.

    Callers passing an explicit ``feature_groups`` list to ``NaiveBayes`` should also omit
    ``drop`` from ``feature_groups`` so dropped groups are not scored as constantly absent.
    """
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


def tune(
    examples: Sequence[Example],
    actions: Sequence[str],
    *,
    key_group: str,
    split_at: float,
    feature_groups: Sequence[str] | None = None,
    grid: Sequence[LearnerConfig] = DEFAULT_GRID,
    overall_grid: Sequence[OverallConfig] = DEFAULT_OVERALL_GRID,
    key_grid: Sequence[KeyConfig] = DEFAULT_KEY_GRID,
    positive_action: str | None = None,
    min_precision: float = 0.70,
    min_recall: float = 0.30,
    min_log_loss_reduction: float = 0.05,
) -> Settings:
    """Tune learner and each baseline strictly on pre-split arrivals, returning frozen Settings.

    Refuses any example with ``arrived >= split_at`` and masks labels whose ``known_at`` falls
    after ``split_at``. Scoring inside the tuning span excludes both initial burn-in and the
    trailing ``max_delay`` window before ``split_at``.
    """
    if not examples:
        raise ValueError("examples must not be empty")
    frozen_actions = validate_actions(actions)
    if not isinstance(key_group, str) or not key_group:
        raise ValueError("key_group must be a non-empty string")
    if not math.isfinite(split_at):
        raise ValueError("split_at must be a finite timestamp")
    if positive_action is not None and positive_action not in frozen_actions:
        raise ValueError(f"positive_action {positive_action!r} not in actions {frozen_actions}")
    if not grid:
        raise ValueError("grid must not be empty")
    if not overall_grid:
        raise ValueError("overall_grid must not be empty")
    if not key_grid:
        raise ValueError("key_grid must not be empty")

    for ex in examples:
        if ex.arrived >= split_at:
            raise ValueError("tune examples must arrive strictly before split_at")

    if feature_groups is not None:
        resolved_groups = tuple(dict.fromkeys(feature_groups))
        if not resolved_groups or any(not isinstance(g, str) or not g for g in resolved_groups):
            raise ValueError("feature_groups entries must be non-empty strings")
    else:
        resolved_groups = tuple(sorted({g for ex in examples for g in ex.groups}))
        if not resolved_groups:
            raise ValueError("examples must provide at least one feature group")

    t_min = min(ex.arrived for ex in examples)
    tune_examples = _mask_after(examples, split_at)
    tune_score_from, tune_score_until = _tune_score_window(tune_examples, t_min, split_at)

    base_tune_cache: dict[tuple[float | None, float, float], _CachedReplay] = {}
    best_cfg = grid[0]
    best_tune_result: ReplayResult | None = None
    for cfg in grid:
        cache_key = (cfg.half_life, cfg.group_prior, cfg.class_prior)
        cached = base_tune_cache.get(cache_key)
        if cached is None:
            candidate = NaiveBayes(
                frozen_actions,
                feature_groups=resolved_groups,
                half_life=cfg.half_life,
                class_prior=cfg.class_prior,
                group_prior=cfg.group_prior,
                temperature=1.0,
            )
            cached = _replay_nb_parts(
                candidate,
                tune_examples,
                score_from=tune_score_from,
                score_until=tune_score_until,
            )
            base_tune_cache[cache_key] = cached
        res = _result_at_temperature(cached, cfg.temperature)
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
            OverallRate(frozen_actions, half_life=ocfg.half_life, class_prior=ocfg.class_prior),
            tune_examples,
            score_from=tune_score_from,
            score_until=tune_score_until,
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
                frozen_actions,
                key_group=key_group,
                half_life=kcfg.half_life,
                class_prior=kcfg.class_prior,
                key_prior=kcfg.key_prior,
            ),
            tune_examples,
            score_from=tune_score_from,
            score_until=tune_score_until,
        )
        if best_key_tune is None or _better_loss(res.mean_log_loss, best_key_tune.mean_log_loss):
            best_key_cfg = kcfg
            best_key_tune = res

    if best_overall_tune is None or best_key_tune is None:
        raise RuntimeError("baseline tuning produced no result")

    if positive_action is not None:
        tune_thr = _to_tuned_threshold(
            select_threshold(
                best_tune_result.scored,
                positive_action,
                min_precision=min_precision,
                min_recall=min_recall,
            ),
            min_precision=min_precision,
            min_recall=min_recall,
        )
        overall_thr = _to_tuned_threshold(
            select_threshold(
                best_overall_tune.scored,
                positive_action,
                min_precision=min_precision,
                min_recall=min_recall,
            ),
            min_precision=min_precision,
            min_recall=min_recall,
        )
        key_thr = _to_tuned_threshold(
            select_threshold(
                best_key_tune.scored,
                positive_action,
                min_precision=min_precision,
                min_recall=min_recall,
            ),
            min_precision=min_precision,
            min_recall=min_recall,
        )
    else:
        tune_thr = None
        overall_thr = None
        key_thr = None

    return Settings(
        split_at=split_at,
        actions=frozen_actions,
        key_group=key_group,
        feature_groups=resolved_groups,
        learner=best_cfg,
        overall=best_overall_cfg,
        key=best_key_cfg,
        positive_action=positive_action,
        min_precision=min_precision,
        min_recall=min_recall,
        min_log_loss_reduction=min_log_loss_reduction,
        tune_threshold=tune_thr,
        overall_tune_threshold=overall_thr,
        key_tune_threshold=key_thr,
    )


def evaluate(
    examples: Sequence[Example],
    settings: Settings,
    *,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
) -> BarReport:
    """Evaluate frozen ``settings`` once on ``examples`` (never tunes or chooses settings).

    Enforces strict equality between the feature groups present in ``examples`` and
    ``settings.feature_groups``: ``evaluate`` receives the full stream (pre-split warmup plus
    post-split test), so strict equality prevents scoring an ablated dataset with full-model
    settings (or full examples with ablated settings) by mistake.
    """
    if not examples:
        raise ValueError("examples must not be empty")

    seen_groups = frozenset(g for ex in examples for g in ex.groups)
    expected_groups = frozenset(settings.feature_groups)
    if seen_groups != expected_groups:
        raise ValueError("example feature groups do not match settings.feature_groups")

    return _evaluate(examples, settings, bootstrap_resamples=bootstrap_resamples, seed=seed)


def _evaluate(
    examples: Sequence[Example],
    settings: Settings,
    *,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
) -> BarReport:
    """Shared evaluation body; callers either enforce strict groups (``evaluate``) or pass
    explicit ``feature_groups`` directly (``tune_and_evaluate``)."""
    if not examples:
        raise ValueError("examples must not be empty")

    model_result = replay(
        NaiveBayes(
            settings.actions,
            feature_groups=settings.feature_groups,
            half_life=settings.learner.half_life,
            class_prior=settings.learner.class_prior,
            group_prior=settings.learner.group_prior,
            temperature=settings.learner.temperature,
        ),
        examples,
        score_from=settings.split_at,
    )
    overall_result = replay(
        OverallRate(
            settings.actions,
            half_life=settings.overall.half_life,
            class_prior=settings.overall.class_prior,
        ),
        examples,
        score_from=settings.split_at,
    )
    key_result = replay(
        PerKeyRate(
            settings.actions,
            key_group=settings.key_group,
            half_life=settings.key.half_life,
            class_prior=settings.key.class_prior,
            key_prior=settings.key.key_prior,
        ),
        examples,
        score_from=settings.split_at,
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
        and interval.estimate >= settings.min_log_loss_reduction
        and math.isfinite(interval.low)
        and interval.low > 0.0
    )

    pos = settings.positive_action
    if pos is not None:
        if (
            settings.tune_threshold is None
            or settings.overall_tune_threshold is None
            or settings.key_tune_threshold is None
        ):
            raise ValueError("settings with positive_action must include tuned thresholds")
        test_threshold = precision_recall_at(
            model_result.scored, pos, settings.tune_threshold.threshold
        )
        better_base_thr = (
            settings.key_tune_threshold if better_name == "key" else settings.overall_tune_threshold
        )
        better_base_test_thr = precision_recall_at(
            better_test_result.scored, pos, better_base_thr.threshold
        )
        model_auc = pr_auc(model_result.scored, pos)
        overall_auc = pr_auc(overall_result.scored, pos)
        key_auc = pr_auc(key_result.scored, pos)
        better_auc = key_auc if better_name == "key" else overall_auc
        passes_thr: bool | None = (
            test_threshold.precision >= settings.min_precision
            and test_threshold.recall >= settings.min_recall
        )
    else:
        test_threshold = None
        better_base_test_thr = None
        model_auc = None
        overall_auc = None
        key_auc = None
        better_auc = None
        passes_thr = None

    return BarReport(
        split_at=settings.split_at,
        chosen_config=settings.learner,
        chosen_overall_config=settings.overall,
        chosen_key_config=settings.key,
        tune_threshold=settings.tune_threshold,
        model=model_result,
        overall_baseline=overall_result,
        key_baseline=key_result,
        better_baseline=better_name,
        vs_better_baseline=interval,
        test_threshold=test_threshold,
        overall_tune_threshold=settings.overall_tune_threshold,
        key_tune_threshold=settings.key_tune_threshold,
        better_baseline_test_threshold=better_base_test_thr,
        model_pr_auc=model_auc,
        overall_pr_auc=overall_auc,
        key_pr_auc=key_auc,
        better_baseline_pr_auc=better_auc,
        passes_log_loss_bar=passes_ll,
        passes_threshold_bar=passes_thr,
    )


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
    """Tune on the first ``tune_fraction`` of the time span via ``tune``, then call ``evaluate``."""
    if not examples:
        raise ValueError("examples must not be empty")
    if not (0.0 < tune_fraction < 1.0):
        raise ValueError("tune_fraction must lie strictly between 0 and 1")

    arrivals = [ex.arrived for ex in examples]
    t_min, t_max = min(arrivals), max(arrivals)
    split_at = t_min + tune_fraction * (t_max - t_min)
    pre_split = [ex for ex in examples if ex.arrived < split_at]
    if not pre_split:
        raise ValueError("no examples arrive before split_at")

    resolved_groups: Sequence[str] | None = feature_groups
    if resolved_groups is None:
        resolved_groups = tuple(sorted({g for ex in examples for g in ex.groups}))

    settings = tune(
        pre_split,
        actions,
        key_group=key_group,
        split_at=split_at,
        feature_groups=resolved_groups,
        grid=grid,
        overall_grid=overall_grid,
        key_grid=key_grid,
        positive_action=positive_action,
        min_precision=min_precision,
        min_recall=min_recall,
        min_log_loss_reduction=min_log_loss_reduction,
    )
    return _evaluate(
        examples,
        settings,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
    )


def slice_scores(
    model_scored: Sequence[ScoredPrediction],
    baseline_scored: Sequence[ScoredPrediction],
    key: Callable[[str], str | None],
    *,
    positive_action: str | None = None,
    model_threshold: float | None = None,
    baseline_threshold: float | None = None,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
) -> dict[str, SliceReport]:
    """Group aligned scored predictions by ``key(entity)`` and compute per-slice improvement."""
    if len(model_scored) != len(baseline_scored):
        raise ValueError("model and baseline scored sequences must have the same length")

    buckets: dict[str, tuple[list[ScoredPrediction], list[ScoredPrediction]]] = defaultdict(
        lambda: ([], [])
    )
    for m, b in zip(model_scored, baseline_scored, strict=True):
        if (m.entity, m.arrived, m.outcome) != (b.entity, b.arrived, b.outcome):
            raise ValueError("model and baseline scored predictions are not aligned")
        bucket = key(m.entity)
        if bucket is None:
            continue
        m_list, b_list = buckets[bucket]
        m_list.append(m)
        b_list.append(b)

    out: dict[str, SliceReport] = {}
    for name in sorted(buckets):
        m_slice, b_slice = buckets[name]
        n = len(m_slice)
        interval = week_bootstrap_improvement(
            m_slice, b_slice, resamples=bootstrap_resamples, seed=seed
        )
        m_auc = pr_auc(m_slice, positive_action) if positive_action is not None else None
        b_auc = pr_auc(b_slice, positive_action) if positive_action is not None else None
        m_thr = (
            precision_recall_at(m_slice, positive_action, model_threshold)
            if positive_action is not None and model_threshold is not None
            else None
        )
        b_thr = (
            precision_recall_at(b_slice, positive_action, baseline_threshold)
            if positive_action is not None and baseline_threshold is not None
            else None
        )
        out[name] = SliceReport(
            slice_key=name,
            count=n,
            model_log_loss=sum(s.log_loss for s in m_slice) / n,
            baseline_log_loss=sum(s.log_loss for s in b_slice) / n,
            model_brier=sum(s.brier for s in m_slice) / n,
            baseline_brier=sum(s.brier for s in b_slice) / n,
            improvement=interval,
            model_pr_auc=m_auc,
            baseline_pr_auc=b_auc,
            model_threshold=m_thr,
            baseline_threshold=b_thr,
        )
    return out


def slice_report(
    report: BarReport,
    key: Callable[[str], str | None],
    *,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
) -> dict[str, SliceReport]:
    """Slice ``report`` against its better baseline using ``key(entity)``."""
    base_scored = (
        report.key_baseline.scored
        if report.better_baseline == "key"
        else report.overall_baseline.scored
    )
    pos = report.test_threshold.action if report.test_threshold is not None else None
    m_thr = report.test_threshold.threshold if report.test_threshold is not None else None
    b_thr = (
        report.better_baseline_test_threshold.threshold
        if report.better_baseline_test_threshold is not None
        else None
    )
    return slice_scores(
        report.model.scored,
        base_scored,
        key,
        positive_action=pos,
        model_threshold=m_thr,
        baseline_threshold=b_thr,
        bootstrap_resamples=bootstrap_resamples,
        seed=seed,
    )


def _replay_nb_parts(
    nb: NaiveBayes,
    examples: Sequence[Example],
    *,
    score_from: float | None = None,
    score_until: float | None = None,
) -> _CachedReplay:
    """Replay ``NaiveBayes`` once and retain unclamped ``(log_pi, raw_evidence)`` parts."""
    ordered = sorted(
        enumerate(examples), key=lambda pair: (pair[1].arrived, pair[1].entity, pair[0])
    )
    pending: list[tuple[float, int, Example]] = []
    recorded: list[_RecordedParts] = []
    counts: Counter[str] = Counter()
    censored = 0

    for seq, ex in ordered:
        while pending and pending[0][0] <= ex.arrived:
            known_at, _, ready = heapq.heappop(pending)
            if ready.outcome is None:
                continue
            nb.update(
                ready.entity,
                ready.groups,
                ready.outcome,
                known_at,
                exposure=ready.exposure,
            )

        if ex.outcome is None:
            censored += 1
            continue

        if ex.known_at is None:
            raise ValueError("labeled examples must have known_at")

        if _in_score_window(ex.arrived, score_from, score_until):
            n_c, log_pi, raw_evidence, group_ll = nb._score_parts(ex.groups, ex.arrived)
            counts[ex.outcome] += 1
            recorded.append(
                _RecordedParts(
                    entity=ex.entity,
                    arrived=ex.arrived,
                    outcome=ex.outcome,
                    known_at=ex.known_at,
                    n_c=tuple(n_c),
                    log_pi=tuple(log_pi),
                    raw_evidence=tuple(raw_evidence),
                    group_ll={g: tuple(vals) for g, vals in group_ll.items()},
                )
            )

        heapq.heappush(pending, (ex.known_at, seq, ex))

    return _CachedReplay(
        nb=nb,
        parts=tuple(recorded),
        total_examples=len(ordered),
        censored=censored,
        per_action_counts=dict(counts),
    )


def _result_at_temperature(cached: _CachedReplay, temperature: float) -> ReplayResult:
    """Build exact ``ReplayResult`` from unclamped cached parts at any ``temperature``."""
    scored: list[ScoredPrediction] = []
    for rec in cached.parts:
        pred = cached.nb._prediction_from_parts(
            rec.n_c,
            rec.log_pi,
            rec.raw_evidence,
            rec.group_ll,
            temperature,
        )
        scored.append(
            ScoredPrediction(
                entity=rec.entity,
                arrived=rec.arrived,
                outcome=rec.outcome,
                known_at=rec.known_at,
                prediction=pred,
                log_loss=log_loss(pred.probabilities, rec.outcome),
                brier=brier_score(pred.probabilities, rec.outcome),
            )
        )
    return _build_replay_result(
        scored, cached.total_examples, cached.censored, cached.per_action_counts
    )


def _build_replay_result(
    scored: Sequence[ScoredPrediction],
    total_examples: int,
    censored: int,
    counts: Mapping[str, int],
) -> ReplayResult:
    if scored:
        mean_ll = sum(s.log_loss for s in scored) / len(scored)
        mean_br = sum(s.brier for s in scored) / len(scored)
    else:
        mean_ll = math.nan
        mean_br = math.nan
    return ReplayResult(
        scored=tuple(scored),
        total_examples=total_examples,
        censored=censored,
        mean_log_loss=mean_ll,
        mean_brier=mean_br,
        per_action_counts=dict(counts),
    )


def _in_score_window(arrived: float, score_from: float | None, score_until: float | None) -> bool:
    if score_from is not None and arrived < score_from:
        return False
    return score_until is None or arrived < score_until


def _tune_score_window(
    tune_examples: Sequence[Example],
    t_min: float,
    split_at: float,
) -> tuple[float | None, float | None]:
    """Exclude initial burn-in and trailing right-censored horizon inside the tuning split.

    At ``t_min + max_delay`` the very first negative-horizon label has just arrived while an
    entire horizon of fast positive labels is already loaded, spiking positive rates. Waiting
    ``2 * max_delay`` lets a full horizon of every class accumulate before tuning scores start.
    """
    delays = [
        ex.known_at - ex.arrived
        for ex in tune_examples
        if ex.outcome is not None and ex.known_at is not None
    ]
    if not delays:
        return None, None
    max_delay = max(delays)
    if max_delay <= 0.0:
        return None, None

    right = split_at - max_delay
    labeled = [ex.arrived for ex in tune_examples if ex.outcome is not None]

    for mult in (2.0, 1.0):
        left = t_min + mult * max_delay
        if left < right and sum(1 for t in labeled if left <= t < right) >= 2:
            return left, right
    if right > t_min and sum(1 for t in labeled if t < right) >= 2:
        return None, right
    left = t_min + max_delay
    if left < split_at and sum(1 for t in labeled if t >= left) >= 2:
        return left, None
    return None, None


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


def _to_tuned_threshold(
    metrics: ThresholdMetrics,
    *,
    min_precision: float,
    min_recall: float,
) -> TunedThreshold:
    return TunedThreshold(
        action=metrics.action,
        threshold=metrics.threshold,
        precision=metrics.precision,
        recall=metrics.recall,
        coverage=metrics.coverage,
        met_bar=metrics.precision >= min_precision and metrics.recall >= min_recall,
    )


def _require(data: Mapping[str, Any], key: str) -> Any:
    if key not in data:
        raise ValueError(f"missing required key {key!r}")
    return data[key]


def _opt_half_life(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("half_life must be a number or null")
    return validate_half_life(float(value))


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a finite number")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite")
    return out


def _unit_float(value: Any, name: str) -> float:
    out = _finite_float(value, name)
    if not (0.0 <= out <= 1.0):
        raise ValueError(f"{name} must lie between 0 and 1")
    return out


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
