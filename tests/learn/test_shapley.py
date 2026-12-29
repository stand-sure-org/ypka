"""Unit tests for exact group Shapley attributions (E8, FR-012, DESIGN section 2)."""

from __future__ import annotations

import math
import random

import pytest

from tests.learn.synthetic import make_multi_cue_binary_stream
from ypka.learn import DAY, Example, NaiveBayes, OverallRate
from ypka.learn.shapley import (
    MAX_GROUPS,
    exact_shapley,
    normalized_shares,
    prediction_loss_shapley,
    prediction_probability_shapley,
    replay_general_subset_shapley,
    replay_loss_shapley,
    share_l1_distance,
    signed_contributions,
    spearman_rank_correlation,
    top_group_agreement,
)


def test_exact_shapley_satisfies_axioms_on_known_cooperative_game() -> None:
    # Classic 3-player game: v({}) = 0, v({a}) = 1, v({b}) = 2, v({c}) = 0 (dummy),
    # v({a, b}) = 6 (synergy +3), v({a, c}) = 1, v({b, c}) = 2, v({a, b, c}) = 6.
    table = {
        frozenset(): 0.0,
        frozenset({"a"}): 1.0,
        frozenset({"b"}): 2.0,
        frozenset({"c"}): 0.0,
        frozenset({"a", "b"}): 6.0,
        frozenset({"a", "c"}): 1.0,
        frozenset({"b", "c"}): 2.0,
        frozenset({"a", "b", "c"}): 6.0,
    }
    phi = exact_shapley(("a", "b", "c"), table.__getitem__)
    assert phi["a"] == pytest.approx(2.5)
    assert phi["b"] == pytest.approx(3.5)
    assert phi["c"] == pytest.approx(0.0)
    assert sum(phi.values()) == pytest.approx(table[frozenset({"a", "b", "c"})])


def test_exact_shapley_symmetry_and_validation() -> None:
    phi = exact_shapley(("g1", "g2", "g3"), lambda s: float(len(s) ** 2))
    assert phi["g1"] == pytest.approx(3.0)
    assert phi["g2"] == pytest.approx(3.0)
    assert phi["g3"] == pytest.approx(3.0)

    with pytest.raises(ValueError, match="at least one"):
        exact_shapley((), lambda _: 0.0)
    with pytest.raises(ValueError, match="unique"):
        exact_shapley(("a", "a"), lambda _: 0.0)
    with pytest.raises(ValueError, match="at most"):
        exact_shapley([f"g{i}" for i in range(MAX_GROUPS + 1)], lambda _: 0.0)
    with pytest.raises(ValueError, match="finite"):
        exact_shapley(("a",), lambda _: math.nan)


def test_signed_contributions_always_oriented_toward_target_action() -> None:
    nb = NaiveBayes(("quiet", "act"), feature_groups=("g1", "g2"), half_life=None, temperature=1.5)
    for i in range(10):
        nb.update(f"p{i}", {"g1": ["hot"], "g2": ["hot"]}, "act", at=float(i))
    for i in range(10, 30):
        nb.update(f"n{i}", {"g1": ["cold"], "g2": ["cold"]}, "quiet", at=float(i))

    # Prediction where "act" wins.
    p_act = nb.predict("q1", {"g1": ["hot"], "g2": ["hot"]}, at=31.0)
    sc_act = signed_contributions(nb, p_act, "act")
    assert sc_act["g1"] > 0.0
    assert sc_act["g2"] > 0.0

    # Prediction where "quiet" wins: signed contributions for "act" must be NEGATIVE.
    p_quiet = nb.predict("q2", {"g1": ["cold"], "g2": ["cold"]}, at=31.0)
    sc_quiet = signed_contributions(nb, p_quiet, "act")
    assert sc_quiet["g1"] < 0.0
    assert sc_quiet["g2"] < 0.0

    # Reconstructing logit from prior_margin + sum(signed) matches predict probabilities exactly.
    prior_logit = nb.prior_margin(31.0, "act", "quiet")
    for pred, sc in ((p_act, sc_act), (p_quiet, sc_quiet)):
        z = prior_logit + sum(sc.values())
        assert 1.0 / (1.0 + math.exp(-z)) == pytest.approx(pred.probabilities["act"], abs=1e-12)


def test_prediction_probability_and_loss_shapley_efficiency_and_nonlinearity() -> None:
    # Rare positive prior (logit = -3.0 => p0 ~= 0.047): +2.0 cue moves probability far more than
    # -2.0 cue even though their additive log-odds contributions have identical magnitude.
    contribs = {"pos_cue": 2.0, "neg_cue": -2.0}
    phi_prob = prediction_probability_shapley(-3.0, contribs)
    p0 = 1.0 / (1.0 + math.exp(3.0))
    p_full = 1.0 / (1.0 + math.exp(3.0))  # +2 and -2 cancel at full set!
    assert sum(phi_prob.values()) == pytest.approx(p_full - p0, abs=1e-12)
    assert phi_prob["pos_cue"] > 0.0
    assert phi_prob["neg_cue"] < 0.0
    assert abs(phi_prob["pos_cue"]) == pytest.approx(abs(phi_prob["neg_cue"]), abs=1e-12)

    # With two unequal cues on skewed prior: positive +1.5 vs negative -1.5 plus a third cue +1.0.
    contribs3 = {"g_pos": 1.5, "g_neg": -1.5, "g_boost": 1.0}
    phi_p3 = prediction_probability_shapley(-3.0, contribs3)
    p_full3 = 1.0 / (1.0 + math.exp(-(-3.0 + 1.0)))
    assert sum(phi_p3.values()) == pytest.approx(p_full3 - p0, abs=1e-12)
    # Equal-magnitude log-odds cues (+1.5 vs -1.5) receive unequal |probability Shapley| values
    # because sigmoid curvature differs around the skewed prior.
    assert abs(phi_p3["g_pos"]) != pytest.approx(abs(phi_p3["g_neg"]), abs=1e-3)

    # Log-loss Shapley efficiency: sum equals loss(empty) - loss(full).
    phi_loss_pos = prediction_loss_shapley(-3.0, contribs3, is_positive=True)
    l0 = -math.log(p0)
    l_full = -math.log(p_full3)
    assert sum(phi_loss_pos.values()) == pytest.approx(l0 - l_full, abs=1e-12)
    assert phi_loss_pos["g_pos"] > 0.0
    assert phi_loss_pos["g_neg"] < 0.0


def test_fast_one_pass_replay_loss_shapley_matches_general_2_to_m_replays() -> None:
    stream = make_multi_cue_binary_stream(weeks=10, per_week=20, seed=42)
    groups = ("key", "topic", "flag", "slot")
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)

    fast = replay_loss_shapley(
        stream,
        ("quiet", "act"),
        groups,
        target_action="act",
        half_life=30.0 * DAY,
        group_prior=2.0,
        class_prior=1.0,
        temperature=2.0,
        score_from=split_at,
    )

    def factory(subset: tuple[str, ...]) -> NaiveBayes | OverallRate:
        if not subset:
            return OverallRate(("quiet", "act"), half_life=30.0 * DAY, class_prior=1.0)
        return NaiveBayes(
            ("quiet", "act"),
            feature_groups=subset,
            half_life=30.0 * DAY,
            class_prior=1.0,
            group_prior=2.0,
            temperature=2.0,
        )

    general_phi, losses_by_subset = replay_general_subset_shapley(
        stream, factory, groups, score_from=split_at
    )

    assert fast.empty_log_loss == pytest.approx(losses_by_subset[frozenset()], abs=1e-12)
    assert fast.full_log_loss == pytest.approx(losses_by_subset[frozenset(groups)], abs=1e-12)
    assert sum(fast.loss_shapley.values()) == pytest.approx(fast.total_reduction, abs=1e-12)
    for g in groups:
        assert fast.loss_shapley[g] == pytest.approx(general_phi[g], abs=1e-12)


def test_redundant_correlated_groups_share_shapley_credit_above_loo() -> None:
    """Two identical copies of one signal have higher Shapley than leave-one-out drop."""
    rng = random.Random(7)  # noqa: S311 - deterministic invented data
    stream: list[Example] = []
    for i in range(400):
        sig = "hot" if rng.random() < 0.25 else "cold"
        p_act = 0.80 if sig == "hot" else 0.08
        outcome = "act" if rng.random() < p_act else "quiet"
        noise = f"n{rng.randrange(15)}"
        stream.append(
            Example(
                entity=f"r{i:04d}",
                groups={"copy_a": [sig], "copy_b": [sig], "noise": [noise]},
                arrived=float(i) * DAY,
                outcome=outcome,
                known_at=float(i) * DAY,
            )
        )

    rep = replay_loss_shapley(
        stream,
        ("quiet", "act"),
        ("copy_a", "copy_b", "noise"),
        target_action="act",
        half_life=None,
        group_prior=2.0,
        temperature=2.0,
        score_from=120.0 * DAY,
    )
    # Symmetric copies get identical Shapley values, and each Shapley value is strictly greater
    # than its leave-one-out log-loss drop (because the other copy covers for it in LOO).
    assert rep.loss_shapley["copy_a"] == pytest.approx(rep.loss_shapley["copy_b"], abs=1e-12)
    assert rep.loss_shapley["copy_a"] > 0.05
    loo_abs = rep.leave_one_out_worsening["copy_a"] * rep.full_log_loss
    assert rep.loss_shapley["copy_a"] > loo_abs
    # Pure noise group has near-zero or negative Shapley credit despite non-zero |contribution|.
    assert rep.loss_shapley["noise"] < 0.01
    assert rep.mean_abs_contribution["noise"] > 0.0
    # Dataset-level |contribution| shares vs net log-loss Shapley shares diverge on noise.
    assert share_l1_distance(rep.mean_abs_contribution, rep.loss_shapley) > 0.05
    assert rep.contrib_vs_loss_shapley.compared > 0
    assert rep.contrib_vs_loss_shapley.mean_sign_agreement > 0.90


def test_rank_and_share_helpers() -> None:
    assert normalized_shares({"a": 2.0, "b": -2.0}, absolute=True) == {
        "a": pytest.approx(0.5),
        "b": pytest.approx(0.5),
    }
    assert normalized_shares({"a": 0.0, "b": 0.0}, absolute=True) == {"a": 0.0, "b": 0.0}
    assert share_l1_distance({"a": 1.0, "b": 0.0}, {"a": 0.0, "b": 1.0}) == pytest.approx(1.0)
    assert spearman_rank_correlation({"a": 1, "b": 2, "c": 3}, {"a": 10, "b": 20, "c": 30}) == (
        pytest.approx(1.0)
    )
    assert spearman_rank_correlation({"a": 1, "b": 2, "c": 3}, {"a": 30, "b": 20, "c": 10}) == (
        pytest.approx(-1.0)
    )
    assert math.isnan(spearman_rank_correlation({"a": 1, "b": 1}, {"a": 1, "b": 2}))
    assert top_group_agreement({"a": 3.0, "b": -1.0}, {"a": -2.0, "b": 0.5}) is True
    assert top_group_agreement({"a": 3.0, "b": -1.0}, {"a": 0.5, "b": -2.0}) is False
    assert top_group_agreement({"a": 0.0, "b": 0.0}, {"a": 1.0, "b": 0.0}) is None
