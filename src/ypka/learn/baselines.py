"""Decayed baselines sharing the ``Learner`` protocol and event-time update rules.

- ``OverallRate``: smoothed, wall-clock decayed global action distribution.
- ``PerKeyRate``: smoothed, wall-clock decayed distribution per value of a configured
  ``key_group``, shrunk toward the decayed overall rate.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from ypka.learn.types import (
    DAY,
    Groups,
    Prediction,
    decay_factor,
    group_tokens,
    top_two_indices,
    validate_actions,
    validate_half_life,
    validate_positive,
    validate_time,
)

_DUST = 1e-15


class OverallRate:
    """Global action-rate baseline with symmetric Dirichlet smoothing and clock decay."""

    def __init__(
        self,
        actions: Sequence[str],
        *,
        half_life: float | None = 30.0 * DAY,
        class_prior: float = 1.0,
    ) -> None:
        self._actions = validate_actions(actions)
        self._index = {action: i for i, action in enumerate(self._actions)}
        self._half_life = validate_half_life(half_life)
        self._class_prior = validate_positive(class_prior, "class_prior")
        self._counts: list[float] = [0.0] * len(self._actions)
        self._last_at: float | None = None

    @property
    def actions(self) -> tuple[str, ...]:
        return self._actions

    @property
    def half_life(self) -> float | None:
        return self._half_life

    def predict(self, entity: str, groups: Groups, at: float) -> Prediction:
        del entity
        validate_time(at, self._last_at, "predict")
        n_c, pi = self._decayed_rate(at)
        log_pi = [math.log(p) for p in pi]
        i1, i2 = top_two_indices(log_pi)
        return Prediction(
            probabilities=dict(zip(self._actions, pi, strict=True)),
            margin=log_pi[i1] - log_pi[i2],
            evidence=n_c[i1],
            contributions={g: 0.0 for g in groups},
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
        del entity, groups, exposure
        validate_time(at, self._last_at, "update")
        idx = self._index.get(outcome)
        if idx is None:
            raise ValueError(f"unknown outcome {outcome!r}; expected one of {self._actions}")
        if self._last_at is not None:
            factor = decay_factor(at - self._last_at, self._half_life)
            self._counts = [c * factor for c in self._counts]
        self._counts[idx] += 1.0
        self._last_at = at

    def _decayed_rate(self, at: float) -> tuple[list[float], list[float]]:
        if self._last_at is None:
            n_c = list(self._counts)
        else:
            factor = decay_factor(at - self._last_at, self._half_life)
            n_c = [c * factor for c in self._counts]
        n_tot = sum(n_c)
        per_class = self._class_prior / len(self._actions)
        denom = n_tot + self._class_prior
        pi = [(c + per_class) / denom for c in n_c]
        return n_c, pi


class PerKeyRate:
    """Per-key action-rate baseline shrunk toward the decayed overall rate."""

    def __init__(
        self,
        actions: Sequence[str],
        *,
        key_group: str,
        half_life: float | None = 30.0 * DAY,
        class_prior: float = 1.0,
        key_prior: float = 2.0,
    ) -> None:
        if not isinstance(key_group, str) or not key_group:
            raise ValueError("key_group must be a non-empty string")
        self._actions = validate_actions(actions)
        self._index = {action: i for i, action in enumerate(self._actions)}
        self._key_group = key_group
        self._half_life = validate_half_life(half_life)
        self._class_prior = validate_positive(class_prior, "class_prior")
        self._key_prior = validate_positive(key_prior, "key_prior")
        self._class_counts: list[float] = [0.0] * len(self._actions)
        self._class_at: float | None = None
        self._key_counts: dict[tuple[str, ...], tuple[list[float], float]] = {}

    @property
    def actions(self) -> tuple[str, ...]:
        return self._actions

    @property
    def key_group(self) -> str:
        return self._key_group

    @property
    def half_life(self) -> float | None:
        return self._half_life

    def predict(self, entity: str, groups: Groups, at: float) -> Prediction:
        del entity
        validate_time(at, self._class_at, "predict")
        _, pi = self._decayed_overall(at)
        key = group_tokens(groups.get(self._key_group))
        entry = self._key_counts.get(key)
        if entry is None:
            m_c = [0.0] * len(self._actions)
            m_tot = 0.0
        else:
            counts, last_at = entry
            factor = decay_factor(at - last_at, self._half_life)
            m_c = [c * factor for c in counts]
            m_tot = sum(m_c)

        denom = m_tot + self._key_prior
        probs = [(m_c[i] + self._key_prior * pi[i]) / denom for i in range(len(self._actions))]
        log_probs = [math.log(p) for p in probs]
        log_pi = [math.log(p) for p in pi]
        i1, i2 = top_two_indices(log_probs)
        margin = log_probs[i1] - log_probs[i2]
        prior_margin = log_pi[i1] - log_pi[i2]
        return Prediction(
            probabilities=dict(zip(self._actions, probs, strict=True)),
            margin=margin,
            evidence=m_c[i1],
            contributions={self._key_group: margin - prior_margin},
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

        key = group_tokens(groups.get(self._key_group))
        entry = self._key_counts.get(key)
        if entry is None:
            counts = [0.0] * len(self._actions)
        else:
            old_counts, last_at = entry
            factor = decay_factor(at - last_at, self._half_life)
            counts = [c * factor if c * factor > _DUST else 0.0 for c in old_counts]
        counts[idx] += 1.0
        self._key_counts[key] = (counts, at)

    def _decayed_overall(self, at: float) -> tuple[list[float], list[float]]:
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
