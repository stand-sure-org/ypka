"""Online Naive Bayes with per-group fixed prior, mean group log-likelihood, and clock decay.

Each feature group ``g`` has a fixed total prior mass ``alpha_g`` anchored to the current
decayed class prior ``pi_c``. For a token ``v`` in group ``g`` with decayed per-class counts
``m_c`` (summing to ``m_tot``):

    p_hat(c | v, g) = (m_c + alpha_g * pi_c) / (m_tot + alpha_g)
    ell_{g, v}(c)   = log(p_hat(c | v, g)) - log(pi_c)

The optional ``temperature`` scales only the summed group evidence, leaving ``log(pi_c)``
unscaled so rare-class base rates are preserved when cooling correlated groups:

    score(c) = log(pi_c) + (sum_g mean_{v in g} ell_{g, v}(c)) / temperature

Properties:
- Unseen tokens (``m_tot == 0``) contribute exactly 0.0 to every class, avoiding minority-class
  inflation under class imbalance.
- Growing vocabulary never dilutes decayed counts because ``alpha_g`` is fixed per group.
- Multi-token groups average ``ell_{g, v}(c)`` across active tokens so long sequences do not
  dominate single-token groups or inflate ``margin``.
- Empty or missing groups receive the explicit ``ABSENT`` sentinel.
- All counts decay identically by elapsed wall-clock time via lazy per-entry timestamps.
- Every ``update`` weighs 1.0 (corrections carry the same weight as observations).
- Note: when positive outcomes become known sooner than negative horizon outcomes, every
  decayed rate runs slightly high at any moment; this affects learner and baselines alike.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from ypka.learn.types import (
    DAY,
    Groups,
    Prediction,
    decay_factor,
    group_tokens,
    normalize_log_scores,
    top_two_indices,
    validate_actions,
    validate_half_life,
    validate_positive,
    validate_time,
)

_DUST = 1e-15


class NaiveBayes:
    """Domain-neutral online Naive Bayes classifier over named discrete feature groups."""

    def __init__(
        self,
        actions: Sequence[str],
        *,
        feature_groups: Sequence[str] | None = None,
        half_life: float | None = 30.0 * DAY,
        class_prior: float = 1.0,
        group_prior: float | Mapping[str, float] = 2.0,
        default_group_prior: float = 2.0,
        temperature: float = 1.0,
    ) -> None:
        self._actions = validate_actions(actions)
        self._index = {action: i for i, action in enumerate(self._actions)}
        self._half_life = validate_half_life(half_life)
        self._class_prior = validate_positive(class_prior, "class_prior")
        self._default_group_prior = validate_positive(default_group_prior, "default_group_prior")
        self._temperature = validate_positive(temperature, "temperature")

        if feature_groups is not None:
            frozen_groups = tuple(dict.fromkeys(feature_groups))
            if any(not isinstance(g, str) or not g for g in frozen_groups):
                raise ValueError("feature_groups entries must be non-empty strings")
            self._feature_groups: tuple[str, ...] | None = frozen_groups
        else:
            self._feature_groups = None

        if isinstance(group_prior, Mapping):
            self._group_priors: dict[str, float] = {
                g: validate_positive(v, f"group_prior[{g!r}]") for g, v in group_prior.items()
            }
            self._scalar_group_prior: float | None = None
        else:
            self._group_priors = {}
            self._scalar_group_prior = validate_positive(group_prior, "group_prior")

        n = len(self._actions)
        self._class_counts: list[float] = [0.0] * n
        self._class_at: float | None = None
        self._token_counts: dict[tuple[str, str], tuple[list[float], float]] = {}

    @property
    def actions(self) -> tuple[str, ...]:
        return self._actions

    @property
    def feature_groups(self) -> tuple[str, ...] | None:
        return self._feature_groups

    @property
    def half_life(self) -> float | None:
        return self._half_life

    @property
    def temperature(self) -> float:
        return self._temperature

    def prior_probabilities(self, at: float) -> dict[str, float]:
        """Current decayed class prior probabilities at ``at`` (read-only)."""
        validate_time(at, self._class_at, "predict")
        _, pi = self._decayed_prior(at)
        return dict(zip(self._actions, pi, strict=True))

    def prior_margin(self, at: float, best: str, second: str) -> float:
        """Unscaled log-odds prior term ``log(pi[best]) - log(pi[second])`` at ``at``."""
        validate_time(at, self._class_at, "predict")
        _, pi = self._decayed_prior(at)
        return math.log(pi[self._index[best]]) - math.log(pi[self._index[second]])

    def predict(self, entity: str, groups: Groups, at: float) -> Prediction:
        del entity  # identity is not a feature unless passed in groups
        n_c, log_pi, raw_evidence, group_ll = self._score_parts(groups, at)
        return self._prediction_from_parts(n_c, log_pi, raw_evidence, group_ll, self._temperature)

    def _score_parts(
        self,
        groups: Groups,
        at: float,
    ) -> tuple[list[float], list[float], list[float], dict[str, list[float]]]:
        """Unclamped prior log-probs and raw summed group evidence at ``at`` (read-only)."""
        validate_time(at, self._class_at, "predict")
        n_c, pi = self._decayed_prior(at)
        log_pi = [math.log(p) for p in pi]
        n_actions = len(self._actions)
        raw_evidence = [0.0] * n_actions

        group_ll: dict[str, list[float]] = {}
        for g, tokens in self._resolve_groups(groups):
            alpha_g = self._alpha_for(g)
            acc = [0.0] * n_actions
            for token in tokens:
                entry = self._token_counts.get((g, token))
                if entry is None:
                    continue
                counts, last_at = entry
                factor = decay_factor(at - last_at, self._half_life)
                if factor == 0.0:
                    continue
                m_c = [c * factor for c in counts]
                m_tot = sum(m_c)
                if m_tot <= _DUST:
                    continue
                denom = m_tot + alpha_g
                for i in range(n_actions):
                    p_hat = (m_c[i] + alpha_g * pi[i]) / denom
                    acc[i] += math.log(p_hat) - log_pi[i]
            inv_len = 1.0 / len(tokens)
            mean_ll = [v * inv_len for v in acc]
            group_ll[g] = mean_ll
            for i in range(n_actions):
                raw_evidence[i] += mean_ll[i]

        return n_c, log_pi, raw_evidence, group_ll

    def _prediction_from_parts(
        self,
        n_c: Sequence[float],
        log_pi: Sequence[float],
        raw_evidence: Sequence[float],
        group_ll: Mapping[str, Sequence[float]],
        temperature: float,
    ) -> Prediction:
        inv_temp = 1.0 / temperature
        scores = [lp + ev * inv_temp for lp, ev in zip(log_pi, raw_evidence, strict=True)]
        probs = normalize_log_scores(scores)
        i1, i2 = top_two_indices(scores)
        margin = scores[i1] - scores[i2]
        contributions = {g: (ll[i1] - ll[i2]) * inv_temp for g, ll in group_ll.items()}
        return Prediction(
            probabilities=dict(zip(self._actions, probs, strict=True)),
            margin=margin,
            evidence=n_c[i1],
            contributions=contributions,
        )

    def update(
        self,
        entity: str,
        groups: Groups,
        outcome: str,
        at: float,
        *,
        exposure: float | None = None,
    ) -> None:
        del entity, exposure
        validate_time(at, self._class_at, "update")
        idx = self._index.get(outcome)
        if idx is None:
            raise ValueError(f"unknown outcome {outcome!r}; expected one of {self._actions}")

        if self._class_at is not None:
            factor = decay_factor(at - self._class_at, self._half_life)
            self._class_counts = [c * factor for c in self._class_counts]
        self._class_counts[idx] += 1.0
        self._class_at = at

        n_actions = len(self._actions)
        for g, tokens in self._resolve_groups(groups):
            for token in tokens:
                key = (g, token)
                entry = self._token_counts.get(key)
                if entry is None:
                    counts = [0.0] * n_actions
                else:
                    old_counts, last_at = entry
                    factor = decay_factor(at - last_at, self._half_life)
                    counts = [c * factor if c * factor > _DUST else 0.0 for c in old_counts]
                counts[idx] += 1.0
                self._token_counts[key] = (counts, at)

    def _alpha_for(self, group: str) -> float:
        if self._scalar_group_prior is not None:
            return self._scalar_group_prior
        return self._group_priors.get(group, self._default_group_prior)

    def _resolve_groups(self, groups: Groups) -> list[tuple[str, tuple[str, ...]]]:
        if self._feature_groups is not None:
            return [(g, group_tokens(groups.get(g))) for g in self._feature_groups]
        return [(g, group_tokens(raw)) for g, raw in groups.items()]

    def _decayed_prior(self, at: float) -> tuple[list[float], list[float]]:
        if self._class_at is None:
            n_c = list(self._class_counts)
        else:
            factor = decay_factor(at - self._class_at, self._half_life)
            n_c = [c * factor for c in self._class_counts]
        n_tot = sum(n_c)
        per_class = self._class_prior / len(self._actions)
        denom = n_tot + self._class_prior
        pi = [(c + per_class) / denom for c in n_c]
        return n_c, pi
