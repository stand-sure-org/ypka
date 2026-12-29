"""Exact group-level Shapley attributions for domain-neutral online learners.

Computes exact coalition Shapley values over named feature groups (``2^M`` subsets, guarded to
``M <= MAX_GROUPS``). Never imports from or names any specific application module (FR-012), and
interacts with ``NaiveBayes`` / ``Learner`` strictly through their public APIs.

Two non-additive value functions are supported without re-tuning hyperparameters:
- **Log-loss reduction:** ``v(S) = loss(empty) - loss(S)``. By linearity of Shapley values, the
  mean of per-entity loss Shapley values equals the Shapley value of dataset-level log-loss
  reduction, directly decomposing total predictive gain across correlated groups.
- **Target-action probability shift:** ``v(S) = p_S(target) - p_empty(target)`` for a single
  prediction, signed consistently for ``target`` rather than best-against-second.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ypka.learn.eval import ablate_groups, log_loss, replay
from ypka.learn.nb import NaiveBayes
from ypka.learn.types import Example, Learner, Prediction

MAX_GROUPS = 12
"""Upper guard on exact ``2^M`` coalition enumeration (``2^12 = 4096``)."""

_EPS = 1e-15


@dataclass(frozen=True, slots=True)
class AgreementSummary:
    """How closely additive group contributions match exact Shapley attributions."""

    compared: int
    """Number of scored entities with non-trivial signal included in the summary."""
    mean_spearman: float
    """Mean Spearman rank correlation of absolute magnitudes across groups."""
    top_group_rate: float
    """Fraction of entities where the highest-magnitude group matches exactly."""
    mean_share_l1: float
    """Mean total-variation distance ``0.5 * sum_g |s_a[g] - s_b[g]|`` on absolute shares."""
    mean_sign_agreement: float
    """Fraction of active group terms whose sign matches between the two attributions."""


@dataclass(frozen=True, slots=True)
class GroupShapleyReport:
    """Exact group-level Shapley decomposition over an event-time replay window."""

    feature_groups: tuple[str, ...]
    target_action: str
    scored_count: int
    empty_log_loss: float
    full_log_loss: float
    total_reduction: float
    """``empty_log_loss - full_log_loss``; equals ``sum(loss_shapley.values())``."""
    loss_shapley: Mapping[str, float]
    """Exact dataset-level Shapley value of each group for log-loss reduction."""
    loss_shapley_shares: Mapping[str, float]
    """Signed share ``loss_shapley[g] / total_reduction`` (sums to 1.0 when total != 0)."""
    leave_one_out_worsening: Mapping[str, float]
    """Relative log-loss increase ``(loss(G \\ {g}) - loss(G)) / loss(G)`` per single group."""
    solo_reduction: Mapping[str, float]
    """Relative log-loss drop ``(loss(empty) - loss({g})) / loss(empty)`` per single group."""
    mean_abs_contribution: Mapping[str, float]
    mean_abs_contribution_shares: Mapping[str, float]
    mean_abs_prob_shapley: Mapping[str, float]
    mean_abs_prob_shapley_shares: Mapping[str, float]
    mean_abs_loss_shapley: Mapping[str, float]
    mean_abs_loss_shapley_shares: Mapping[str, float]
    contrib_vs_prob_shapley: AgreementSummary
    contrib_vs_loss_shapley: AgreementSummary


def exact_shapley(
    groups: Sequence[str],
    value: Callable[[frozenset[str]], float],
) -> dict[str, float]:
    """Exact Shapley values over ``groups`` for an arbitrary coalition value function ``value``."""
    ordered = _validate_groups(groups)
    m = len(ordered)
    n_masks = 1 << m

    values = [0.0] * n_masks
    for mask in range(n_masks):
        subset = frozenset(ordered[i] for i in range(m) if mask & (1 << i))
        val = float(value(subset))
        if not math.isfinite(val):
            raise ValueError("coalition value must be finite")
        values[mask] = val

    return _shapley_from_mask_values(ordered, values)


def signed_contributions(
    nb: NaiveBayes,
    pred: Prediction,
    target_action: str,
) -> dict[str, float]:
    """Per-group log-odds contributions signed for ``target_action`` vs. the other action.

    Requires a binary ``NaiveBayes`` so that every entity uses one consistent sign convention
    (positive pushes toward ``target_action``; negative pushes away), regardless of which action
    scored highest.
    """
    actions = nb.actions
    if len(actions) != 2:
        raise ValueError("signed_contributions requires a binary learner with exactly two actions")
    if target_action not in actions:
        raise ValueError(f"target_action {target_action!r} not in learner actions {actions}")
    top = sorted(actions, key=lambda a: (-pred.probabilities[a], actions.index(a)))[0]
    sign = 1.0 if top == target_action else -1.0
    return {g: sign * float(v) for g, v in pred.contributions.items()}


def prediction_probability_shapley(
    prior_logit: float,
    signed_contribs: Mapping[str, float],
    *,
    groups: Sequence[str] | None = None,
) -> dict[str, float]:
    """Exact group Shapley values for ``p_S(target) - p_empty(target)`` on one prediction."""
    ordered = _validate_groups(tuple(signed_contribs) if groups is None else groups)
    logits = _subset_logits(prior_logit, signed_contribs, ordered)
    p0 = _sigmoid(logits[0])
    values = [_sigmoid(z) - p0 for z in logits]
    return _shapley_from_mask_values(ordered, values)


def prediction_loss_shapley(
    prior_logit: float,
    signed_contribs: Mapping[str, float],
    *,
    is_positive: bool,
    groups: Sequence[str] | None = None,
) -> dict[str, float]:
    """Exact group Shapley values for ``loss(empty) - loss(S)`` on one labeled prediction."""
    ordered = _validate_groups(tuple(signed_contribs) if groups is None else groups)
    logits = _subset_logits(prior_logit, signed_contribs, ordered)
    base_loss = _binary_log_loss(logits[0], is_positive)
    values = [base_loss - _binary_log_loss(z, is_positive) for z in logits]
    return _shapley_from_mask_values(ordered, values)


def replay_loss_shapley(
    examples: Sequence[Example],
    actions: Sequence[str],
    feature_groups: Sequence[str],
    *,
    target_action: str,
    half_life: float | None,
    group_prior: float | Mapping[str, float] = 2.0,
    class_prior: float = 1.0,
    temperature: float = 1.0,
    score_from: float | None = None,
    score_until: float | None = None,
) -> GroupShapleyReport:
    """Exact 2^M group Shapley report for a frozen binary ``NaiveBayes`` in one event-time pass.

    Uses only the public ``NaiveBayes`` API (``predict``, ``update``, ``prior_margin``). Matches
    2^M independent ``eval.replay`` runs on ablated ``NaiveBayes`` instances identically because
    each group's counts update independently under fixed hyperparameters.
    """
    ordered_groups = _validate_groups(feature_groups)
    nb = NaiveBayes(
        actions,
        feature_groups=ordered_groups,
        half_life=half_life,
        class_prior=class_prior,
        group_prior=group_prior,
        temperature=temperature,
    )
    if len(nb.actions) != 2:
        raise ValueError("replay_loss_shapley requires exactly two actions")
    if target_action not in nb.actions:
        raise ValueError(f"target_action {target_action!r} not in actions {nb.actions}")
    other_action = next(a for a in nb.actions if a != target_action)

    m = len(ordered_groups)
    n_masks = 1 << m
    weights = _shapley_weights(m)

    ordered = sorted(
        enumerate(examples), key=lambda pair: (pair[1].arrived, pair[1].entity, pair[0])
    )
    pending: list[tuple[float, int, Example]] = []

    scored_count = 0
    subset_loss_sums = [0.0] * n_masks
    abs_contrib_sums = [0.0] * m
    abs_prob_sums = [0.0] * m
    abs_loss_sums = [0.0] * m

    prob_acc = _AgreementAccumulator()
    loss_acc = _AgreementAccumulator()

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

        pred = nb.predict(ex.entity, ex.groups, ex.arrived)
        if ex.outcome is None:
            continue
        if ex.known_at is None:
            raise ValueError("labeled examples must have known_at")
        heapq.heappush(pending, (ex.known_at, seq, ex))

        if (score_from is not None and ex.arrived < score_from) or (
            score_until is not None and ex.arrived >= score_until
        ):
            continue

        scored_count += 1
        prior_logit = nb.prior_margin(ex.arrived, target_action, other_action)
        signed = signed_contributions(nb, pred, target_action)
        contribs_vec = [signed.get(g, 0.0) for g in ordered_groups]
        logits = _subset_logits_vec(prior_logit, contribs_vec)

        is_pos = ex.outcome == target_action
        p0 = _sigmoid(logits[0])
        prob_vals = [_sigmoid(z) - p0 for z in logits]
        losses = [_binary_log_loss(z, is_pos) for z in logits]
        l0 = losses[0]
        loss_vals = [l0 - lv for lv in losses]

        for mask in range(n_masks):
            subset_loss_sums[mask] += losses[mask]

        phi_prob = _shapley_vec(m, weights, prob_vals)
        phi_loss = _shapley_vec(m, weights, loss_vals)

        for i in range(m):
            abs_contrib_sums[i] += abs(contribs_vec[i])
            abs_prob_sums[i] += abs(phi_prob[i])
            abs_loss_sums[i] += abs(phi_loss[i])

        contrib_map = dict(zip(ordered_groups, contribs_vec, strict=True))
        aligned_contrib = {g: (v if is_pos else -v) for g, v in contrib_map.items()}
        prob_map = dict(zip(ordered_groups, phi_prob, strict=True))
        loss_map = dict(zip(ordered_groups, phi_loss, strict=True))
        prob_acc.add(contrib_map, prob_map)
        loss_acc.add(aligned_contrib, loss_map)

    if scored_count == 0:
        empty_map = {g: math.nan for g in ordered_groups}
        empty_agr = AgreementSummary(0, math.nan, math.nan, math.nan, math.nan)
        return GroupShapleyReport(
            feature_groups=ordered_groups,
            target_action=target_action,
            scored_count=0,
            empty_log_loss=math.nan,
            full_log_loss=math.nan,
            total_reduction=math.nan,
            loss_shapley=empty_map,
            loss_shapley_shares=empty_map,
            leave_one_out_worsening=empty_map,
            solo_reduction=empty_map,
            mean_abs_contribution=empty_map,
            mean_abs_contribution_shares=empty_map,
            mean_abs_prob_shapley=empty_map,
            mean_abs_prob_shapley_shares=empty_map,
            mean_abs_loss_shapley=empty_map,
            mean_abs_loss_shapley_shares=empty_map,
            contrib_vs_prob_shapley=empty_agr,
            contrib_vs_loss_shapley=empty_agr,
        )

    inv_n = 1.0 / scored_count
    mean_losses = [s * inv_n for s in subset_loss_sums]
    empty_ll = mean_losses[0]
    full_mask = n_masks - 1
    full_ll = mean_losses[full_mask]
    total_red = empty_ll - full_ll

    mean_reductions = [empty_ll - lv for lv in mean_losses]
    loss_shapley = _shapley_from_mask_values(ordered_groups, mean_reductions)

    loo: dict[str, float] = {}
    solo: dict[str, float] = {}
    for i, g in enumerate(ordered_groups):
        bit = 1 << i
        loo_ll = mean_losses[full_mask ^ bit]
        loo[g] = (loo_ll - full_ll) / full_ll if full_ll > 0.0 else math.nan
        solo_ll = mean_losses[bit]
        solo[g] = (empty_ll - solo_ll) / empty_ll if empty_ll > 0.0 else math.nan

    mean_abs_c = {g: abs_contrib_sums[i] * inv_n for i, g in enumerate(ordered_groups)}
    mean_abs_p = {g: abs_prob_sums[i] * inv_n for i, g in enumerate(ordered_groups)}
    mean_abs_l = {g: abs_loss_sums[i] * inv_n for i, g in enumerate(ordered_groups)}

    return GroupShapleyReport(
        feature_groups=ordered_groups,
        target_action=target_action,
        scored_count=scored_count,
        empty_log_loss=empty_ll,
        full_log_loss=full_ll,
        total_reduction=total_red,
        loss_shapley=loss_shapley,
        loss_shapley_shares=normalized_shares(loss_shapley, absolute=False),
        leave_one_out_worsening=loo,
        solo_reduction=solo,
        mean_abs_contribution=mean_abs_c,
        mean_abs_contribution_shares=normalized_shares(mean_abs_c, absolute=True),
        mean_abs_prob_shapley=mean_abs_p,
        mean_abs_prob_shapley_shares=normalized_shares(mean_abs_p, absolute=True),
        mean_abs_loss_shapley=mean_abs_l,
        mean_abs_loss_shapley_shares=normalized_shares(mean_abs_l, absolute=True),
        contrib_vs_prob_shapley=prob_acc.finish(),
        contrib_vs_loss_shapley=loss_acc.finish(),
    )


def replay_general_subset_shapley(
    examples: Sequence[Example],
    learner_factory: Callable[[tuple[str, ...]], Learner],
    feature_groups: Sequence[str],
    *,
    score_from: float | None = None,
    score_until: float | None = None,
) -> tuple[dict[str, float], dict[frozenset[str], float]]:
    """Exact 2^M dataset-level log-loss Shapley for any ``Learner`` (binary or multiclass).

    Replays ``learner_factory(subset_groups)`` on ablated examples for every subset ``S`` of
    ``feature_groups``. Returns ``(shapley_values, mean_log_loss_by_subset)``.
    """
    ordered = _validate_groups(feature_groups)
    all_set = frozenset(ordered)
    losses_by_subset: dict[frozenset[str], float] = {}

    def subset_loss(subset: frozenset[str]) -> float:
        sub_tuple = tuple(g for g in ordered if g in subset)
        dropped = all_set - subset
        stream = ablate_groups(examples, dropped) if dropped else examples
        res = replay(
            learner_factory(sub_tuple), stream, score_from=score_from, score_until=score_until
        )
        losses_by_subset[subset] = res.mean_log_loss
        return res.mean_log_loss

    empty_ll = subset_loss(frozenset())

    def value(subset: frozenset[str]) -> float:
        ll = losses_by_subset.get(subset)
        if ll is None:
            ll = subset_loss(subset)
        return empty_ll - ll

    return exact_shapley(ordered, value), losses_by_subset


def normalized_shares(
    values: Mapping[str, float],
    *,
    absolute: bool = False,
) -> dict[str, float]:
    """Normalize a group mapping to shares summing to 1.0 (or 0.0 when total is zero)."""
    if absolute:
        mags = {g: abs(float(v)) for g, v in values.items()}
        total = sum(mags.values())
        return {g: (m / total if total > 0.0 else 0.0) for g, m in mags.items()}
    total = sum(float(v) for v in values.values())
    if total == 0.0 or not math.isfinite(total):
        return {g: 0.0 for g in values}
    return {g: float(v) / total for g, v in values.items()}


def share_l1_distance(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    """Total-variation distance ``0.5 * sum_g |share_a[g] - share_b[g]|`` on absolute shares."""
    sa = normalized_shares(a, absolute=True)
    sb = normalized_shares(b, absolute=True)
    keys = set(sa) | set(sb)
    return 0.5 * sum(abs(sa.get(g, 0.0) - sb.get(g, 0.0)) for g in keys)


def spearman_rank_correlation(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    """Spearman rank correlation between two group mappings (average ranks for ties).

    Returns ``nan`` when fewer than 2 groups exist or either mapping is constant.
    """
    keys = sorted(set(a) & set(b))
    if len(keys) < 2:
        return math.nan
    ra = _average_ranks([float(a[k]) for k in keys])
    rb = _average_ranks([float(b[k]) for k in keys])
    return _pearson(ra, rb)


def top_group_agreement(a: Mapping[str, float], b: Mapping[str, float]) -> bool | None:
    """Whether ``a`` and ``b`` agree on the highest-magnitude group(s); ``None`` if all zero."""
    keys = sorted(set(a) & set(b))
    if not keys:
        return None
    max_a = max(abs(float(a[k])) for k in keys)
    max_b = max(abs(float(b[k])) for k in keys)
    if max_a <= _EPS or max_b <= _EPS:
        return None
    top_a = {k for k in keys if abs(float(a[k])) >= max_a - 1e-12}
    top_b = {k for k in keys if abs(float(b[k])) >= max_b - 1e-12}
    return top_a == top_b


class _AgreementAccumulator:
    __slots__ = (
        "_l1_sum",
        "_n",
        "_sign_hits",
        "_sign_n",
        "_spearman_n",
        "_spearman_sum",
        "_top_hits",
    )

    def __init__(self) -> None:
        self._n = 0
        self._spearman_sum = 0.0
        self._spearman_n = 0
        self._top_hits = 0
        self._l1_sum = 0.0
        self._sign_hits = 0
        self._sign_n = 0

    def add(self, a: Mapping[str, float], b: Mapping[str, float]) -> None:
        top = top_group_agreement(a, b)
        if top is None:
            return
        self._n += 1
        if top:
            self._top_hits += 1
        self._l1_sum += share_l1_distance(a, b)

        abs_a = {k: abs(v) for k, v in a.items()}
        abs_b = {k: abs(v) for k, v in b.items()}
        rho = spearman_rank_correlation(abs_a, abs_b)
        if math.isfinite(rho):
            self._spearman_sum += rho
            self._spearman_n += 1

        for k, va in a.items():
            vb = b[k]
            if abs(va) > _EPS and abs(vb) > _EPS:
                self._sign_n += 1
                if (va > 0.0) == (vb > 0.0):
                    self._sign_hits += 1

    def finish(self) -> AgreementSummary:
        if self._n == 0:
            return AgreementSummary(0, math.nan, math.nan, math.nan, math.nan)
        return AgreementSummary(
            compared=self._n,
            mean_spearman=(
                self._spearman_sum / self._spearman_n if self._spearman_n > 0 else math.nan
            ),
            top_group_rate=self._top_hits / self._n,
            mean_share_l1=self._l1_sum / self._n,
            mean_sign_agreement=(self._sign_hits / self._sign_n if self._sign_n > 0 else math.nan),
        )


def _validate_groups(groups: Sequence[str]) -> tuple[str, ...]:
    ordered = tuple(groups)
    if not ordered:
        raise ValueError("at least one feature group is required")
    if len(ordered) > MAX_GROUPS:
        raise ValueError(f"exact Shapley supports at most {MAX_GROUPS} groups, got {len(ordered)}")
    if any(not isinstance(g, str) or not g for g in ordered):
        raise ValueError("feature group names must be non-empty strings")
    if len(set(ordered)) != len(ordered):
        raise ValueError("feature group names must be unique")
    return ordered


def _shapley_weights(m: int) -> list[float]:
    fact_m = math.factorial(m)
    return [math.factorial(s) * math.factorial(m - s - 1) / fact_m for s in range(m)]


def _shapley_vec(m: int, weights: Sequence[float], values: Sequence[float]) -> list[float]:
    n_masks = 1 << m
    out = [0.0] * m
    for i in range(m):
        bit = 1 << i
        acc = 0.0
        for mask in range(n_masks):
            if mask & bit:
                continue
            acc += weights[mask.bit_count()] * (values[mask | bit] - values[mask])
        out[i] = acc
    return out


def _shapley_from_mask_values(
    ordered: tuple[str, ...],
    values: Sequence[float],
) -> dict[str, float]:
    m = len(ordered)
    vec = _shapley_vec(m, _shapley_weights(m), values)
    return dict(zip(ordered, vec, strict=True))


def _subset_logits(
    prior_logit: float,
    signed_contribs: Mapping[str, float],
    ordered: tuple[str, ...],
) -> list[float]:
    vec = [float(signed_contribs.get(g, 0.0)) for g in ordered]
    return _subset_logits_vec(prior_logit, vec)


def _subset_logits_vec(prior_logit: float, contribs: Sequence[float]) -> list[float]:
    if not math.isfinite(prior_logit) or any(not math.isfinite(c) for c in contribs):
        raise ValueError("logits and contributions must be finite")
    m = len(contribs)
    logits = [0.0] * (1 << m)
    logits[0] = prior_logit
    for i, c in enumerate(contribs):
        bit = 1 << i
        for mask in range(bit):
            logits[mask | bit] = logits[mask] + c
    return logits


def _sigmoid(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _binary_log_loss(logit: float, is_positive: bool) -> float:
    p = _sigmoid(logit) if is_positive else _sigmoid(-logit)
    return log_loss({"y": p}, "y", eps=_EPS)


def _average_ranks(values: Sequence[float]) -> list[float]:
    n = len(values)
    indexed = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    pos = 0
    while pos < n:
        end = pos + 1
        while end < n and values[indexed[end]] == values[indexed[pos]]:
            end += 1
        avg_rank = 0.5 * (pos + 1 + end)
        for j in range(pos, end):
            ranks[indexed[j]] = avg_rank
        pos = end
    return ranks


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    if dx <= 0.0 or dy <= 0.0:
        return math.nan
    return num / math.sqrt(dx * dy)
