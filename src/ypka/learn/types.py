"""Domain-neutral types and shared math helpers for online discrete learning.

Every timestamp ``at`` is measured in seconds on a single monotonic clock.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

DAY: float = 86_400.0
WEEK: float = 7.0 * DAY
ABSENT: str = "\x00absent"
"""Explicit sentinel recorded when a feature group has no tokens for an entity."""

Groups = Mapping[str, Sequence[str]]


@dataclass(frozen=True, slots=True)
class Prediction:
    """Output of ``Learner.predict`` for one entity at one point in time."""

    probabilities: Mapping[str, float]
    """Normalized probability for each action; sums to 1.0."""
    margin: float
    """Log-odds of the top action against the runner-up (>= 0.0)."""
    evidence: float
    """Decayed observation count supporting the top action."""
    contributions: Mapping[str, float]
    """Per-feature-group log-odds terms; with the prior term they sum to ``margin``."""


class Learner(Protocol):
    """Protocol shared by online learners and decayed baselines."""

    @property
    def actions(self) -> tuple[str, ...]: ...

    def predict(self, entity: str, groups: Groups, at: float) -> Prediction: ...

    def update(
        self,
        entity: str,
        groups: Groups,
        outcome: str,
        at: float,
        *,
        exposure: float | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class Example:
    """One timestamped entity in an event-time evaluation stream."""

    entity: str
    groups: Groups
    arrived: float
    outcome: str | None
    known_at: float | None
    exposure: float | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.arrived):
            raise ValueError("arrived must be a finite timestamp")
        if self.outcome is not None:
            if self.known_at is None or not math.isfinite(self.known_at):
                raise ValueError("labeled examples must have a finite known_at timestamp")
            if self.known_at < self.arrived:
                raise ValueError("known_at cannot precede arrived")
        elif self.known_at is not None:
            if not math.isfinite(self.known_at):
                raise ValueError("known_at must be finite when provided")
            if self.known_at < self.arrived:
                raise ValueError("known_at cannot precede arrived")
        if self.exposure is not None and (not math.isfinite(self.exposure) or self.exposure < 0.0):
            raise ValueError("exposure must be finite and non-negative")


def validate_actions(actions: Sequence[str]) -> tuple[str, ...]:
    """Validate and freeze the ordered action space (at least two distinct non-empty names)."""
    frozen = tuple(actions)
    if len(frozen) < 2:
        raise ValueError("at least two distinct actions are required")
    if any(not isinstance(a, str) or not a for a in frozen):
        raise ValueError("every action must be a non-empty string")
    if len(set(frozen)) != len(frozen):
        raise ValueError("actions must be unique")
    return frozen


def validate_half_life(half_life: float | None) -> float | None:
    """Validate wall-clock half-life in seconds (``None`` or ``inf`` disables decay)."""
    if half_life is None or math.isinf(half_life):
        if half_life is not None and half_life < 0:
            raise ValueError("half_life must be positive")
        return None
    if not math.isfinite(half_life) or half_life <= 0.0:
        raise ValueError("half_life must be positive and finite, or None")
    return float(half_life)


def validate_positive(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be finite and positive")
    return float(value)


def validate_time(at: float, last_at: float | None, label: str) -> None:
    if not math.isfinite(at):
        raise ValueError(f"{label} time must be finite")
    if last_at is not None and at < last_at:
        raise ValueError(f"{label} time {at} precedes latest update {last_at}")


def decay_factor(elapsed: float, half_life: float | None) -> float:
    """Wall-clock exponential decay factor ``0.5 ** (elapsed / half_life)``."""
    if half_life is None or elapsed <= 0.0:
        return 1.0
    exponent = elapsed / half_life
    if exponent >= 1022.0:
        return 0.0
    return 0.5**exponent


def group_tokens(raw: Sequence[str] | None) -> tuple[str, ...]:
    """Deduplicate tokens while preserving order; empty/missing yields explicit ``ABSENT``."""
    if not raw:
        return (ABSENT,)
    return tuple(dict.fromkeys(raw))


def normalize_log_scores(scores: Sequence[float]) -> list[float]:
    """Numerically stable softmax from unnormalized log-scores."""
    peak = max(scores)
    shifted = [math.exp(s - peak) for s in scores]
    total = sum(shifted)
    return [v / total for v in shifted]


def top_two_indices(scores: Sequence[float]) -> tuple[int, int]:
    """Return indices of the highest and second-highest scores (tie-broken by action order)."""
    ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
    return ranked[0], ranked[1]
