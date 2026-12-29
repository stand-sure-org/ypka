"""Invented deterministic streams for testing ypka.learn (no real data)."""

from __future__ import annotations

import math
import random

from ypka.learn import DAY, Example

_T0 = 1_700_000_000.0


def _softmax(logits: list[float]) -> list[float]:
    peak = max(logits)
    exps = [math.exp(x - peak) for x in logits]
    total = sum(exps)
    return [v / total for v in exps]


def _draw(rng: random.Random, actions: tuple[str, ...], probs: list[float]) -> str:
    u = rng.random()
    acc = 0.0
    for action, p in zip(actions, probs, strict=True):
        acc += p
        if u <= acc:
            return action
    return actions[-1]


def make_multi_cue_binary_stream(
    *,
    weeks: int = 24,
    per_week: int = 40,
    horizon: float = 7.0 * DAY,
    censored_rate: float = 0.05,
    seed: int = 42,
) -> list[Example]:
    """2-action stream where both ``key`` and non-key groups carry strong signal.

    Each key sends a mix of outcomes so a per-key table alone cannot reach the bar,
    while combining ``key``, ``topic``, ``flag``, and ``slot`` separates them cleanly.
    """
    rng = random.Random(seed)  # noqa: S311 - deterministic invented data
    keys = [f"k{i:02d}" for i in range(12)]
    key_bias = {k: (2.2 if i < 4 else -2.0 if i >= 8 else 0.0) for i, k in enumerate(keys)}
    urgent_words = ("t_urgent", "t_block", "t_review", "t_approve")
    routine_words = ("t_digest", "t_notice", "t_summary", "t_receipt")
    filler_words = tuple(f"t_fill_{i}" for i in range(40))

    out: list[Example] = []
    total = weeks * per_week
    span = weeks * 7.0 * DAY
    for idx in range(total):
        arrived = _T0 + (idx / total) * span + rng.uniform(0.0, 600.0)
        key = rng.choice(keys)
        is_urgent = rng.random() < 0.30
        has_flag = rng.random() < (0.10 if is_urgent else 0.70)
        slot = rng.choice(("s_am", "s_pm", "s_eve"))

        topic_tokens = [
            rng.choice(urgent_words if is_urgent else routine_words),
            rng.choice(filler_words),
        ]
        if rng.random() < 0.4:
            topic_tokens.append(rng.choice(filler_words))

        logit_act = (
            -1.4
            + key_bias[key]
            + (2.4 if is_urgent else -1.3)
            + (-1.4 if has_flag else 0.8)
            + (0.5 if slot == "s_am" else -0.3 if slot == "s_eve" else 0.0)
        )
        p_act = 1.0 / (1.0 + math.exp(-logit_act))
        outcome: str | None = "act" if rng.random() < p_act else "quiet"
        if rng.random() < censored_rate:
            outcome = None
            known_at = None
        elif outcome == "act":
            known_at = arrived + rng.uniform(0.1 * DAY, 2.5 * DAY)
        else:
            known_at = arrived + horizon

        out.append(
            Example(
                entity=f"e{idx:05d}",
                groups={
                    "key": [key],
                    "topic": topic_tokens,
                    "flag": ["automated"] if has_flag else [],
                    "slot": [slot],
                },
                arrived=arrived,
                outcome=outcome,
                known_at=known_at,
            )
        )
    out.sort(key=lambda e: e.arrived)
    return out


def make_multi_cue_multiclass_stream(
    *,
    weeks: int = 24,
    per_week: int = 45,
    horizon: float = 5.0 * DAY,
    seed: int = 7,
) -> list[Example]:
    """4-action stream testing multiclass probabilities, margins, and log-loss lift."""
    rng = random.Random(seed)  # noqa: S311 - deterministic invented data
    actions = ("act", "hold", "file", "skip")
    keys = [f"k{i:02d}" for i in range(16)]
    key_pref = {k: i % 4 for i, k in enumerate(keys)}
    cues = ("c_act", "c_hold", "c_file", "c_skip")
    bands = ("b_high", "b_med", "b_low")

    out: list[Example] = []
    total = weeks * per_week
    span = weeks * 7.0 * DAY
    for idx in range(total):
        arrived = _T0 + (idx / total) * span
        key = rng.choice(keys)
        cue_idx = rng.randrange(4)
        band = bands[cue_idx % 3]
        logits = [0.0, 0.0, 0.0, 0.0]
        logits[key_pref[key]] += 1.0
        logits[cue_idx] += 2.2
        if band == "b_high":
            logits[0] += 0.6
        elif band == "b_low":
            logits[3] += 0.6
        probs = _softmax(logits)
        outcome = _draw(rng, actions, probs)
        delay = rng.uniform(0.2 * DAY, 2.0 * DAY) if outcome in ("act", "hold") else horizon
        out.append(
            Example(
                entity=f"m{idx:05d}",
                groups={
                    "key": [key],
                    "cue": [cues[cue_idx], f"noise_{rng.randrange(25)}"],
                    "band": [band],
                },
                arrived=arrived,
                outcome=outcome,
                known_at=arrived + delay,
            )
        )
    return out


def make_key_only_stream(
    *,
    weeks: int = 24,
    per_week: int = 40,
    horizon: float = 3.0 * DAY,
    seed: int = 19,
) -> list[Example]:
    """2-action stream where ONLY ``key`` predicts outcome; other groups are pure noise."""
    rng = random.Random(seed)  # noqa: S311 - deterministic invented data
    keys = [f"k{i:02d}" for i in range(12)]
    probs = {k: (0.85 if i < 4 else 0.15 if i >= 8 else 0.50) for i, k in enumerate(keys)}

    out: list[Example] = []
    total = weeks * per_week
    span = weeks * 7.0 * DAY
    for idx in range(total):
        arrived = _T0 + (idx / total) * span
        key = rng.choice(keys)
        outcome = "act" if rng.random() < probs[key] else "quiet"
        known_at = arrived + (0.5 * DAY if outcome == "act" else horizon)
        out.append(
            Example(
                entity=f"ko{idx:05d}",
                groups={
                    "key": [key],
                    "topic": [f"n{rng.randrange(20)}", f"n{rng.randrange(20)}"],
                    "flag": ["on"] if rng.random() < 0.5 else [],
                    "slot": [rng.choice(("s0", "s1", "s2"))],
                },
                arrived=arrived,
                outcome=outcome,
                known_at=known_at,
            )
        )
    return out


def make_drift_stream(
    *,
    weeks: int = 24,
    per_week: int = 35,
    seed: int = 101,
) -> tuple[list[Example], float]:
    """2-action stream whose feature-to-outcome mapping reverses cleanly at the midpoint."""
    rng = random.Random(seed)  # noqa: S311 - deterministic invented data
    total = weeks * per_week
    span = weeks * 7.0 * DAY
    midpoint = _T0 + 0.5 * span
    out: list[Example] = []
    for idx in range(total):
        arrived = _T0 + (idx / total) * span
        after_drift = arrived >= midpoint
        key = rng.choice(("k_a", "k_b", "k_c", "k_d"))
        cue = rng.choice(("c_pos", "c_neg"))
        score = (1.6 if key in ("k_a", "k_b") else -1.6) + (1.4 if cue == "c_pos" else -1.4)
        if after_drift:
            score = -score
        p_act = 1.0 / (1.0 + math.exp(-score))
        outcome = "act" if rng.random() < p_act else "quiet"
        out.append(
            Example(
                entity=f"d{idx:05d}",
                groups={"key": [key], "cue": [cue]},
                arrived=arrived,
                outcome=outcome,
                known_at=arrived + 0.5 * DAY,
            )
        )
    return out, midpoint
