"""Unit tests for NaiveBayes (FR-013, FR-014, FR-015, FR-016, DESIGN section 2)."""

from __future__ import annotations

import inspect
import math

import pytest

from ypka.learn import DAY, NaiveBayes


def test_cold_start_is_uniform_with_zero_margin_and_evidence() -> None:
    nb = NaiveBayes(("a", "b", "c"), feature_groups=("g1", "g2"))
    pred = nb.predict("e1", {"g1": ["x"], "g2": ["y", "z"]}, at=100.0)
    assert pred.probabilities == pytest.approx({"a": 1 / 3, "b": 1 / 3, "c": 1 / 3})
    assert pred.margin == pytest.approx(0.0)
    assert pred.evidence == pytest.approx(0.0)
    assert pred.contributions == {"g1": 0.0, "g2": 0.0}


@pytest.mark.parametrize(
    "actions",
    [
        ("no", "yes"),
        ("act", "hold", "file"),
        ("act", "hold", "file", "skip"),
    ],
)
def test_works_for_two_and_more_actions_and_contributions_sum_to_margin(
    actions: tuple[str, ...],
) -> None:
    nb = NaiveBayes(actions, feature_groups=("g1", "g2", "g3"), half_life=30.0 * DAY)
    t = 1_000.0
    for step in range(24):
        outcome = actions[step % len(actions)]
        groups = {
            "g1": [f"k_{step % len(actions)}"],
            "g2": [f"w_{step % len(actions)}", "w_shared"],
            "g3": [] if step % 2 == 0 else ["present"],
        }
        nb.update(f"e{step}", groups, outcome, at=t + step * 3600.0)

    probe_t = t + 30 * 3600.0
    pred = nb.predict("probe", {"g1": ["k_0"], "g2": ["w_0", "w_unseen"], "g3": []}, at=probe_t)
    assert set(pred.probabilities) == set(actions)
    assert sum(pred.probabilities.values()) == pytest.approx(1.0)
    assert pred.margin >= 0.0
    assert pred.evidence > 0.0

    ranked = sorted(actions, key=lambda a: (-pred.probabilities[a], actions.index(a)))
    prior_term = nb.prior_margin(probe_t, ranked[0], ranked[1])
    assert prior_term + sum(pred.contributions.values()) == pytest.approx(pred.margin, abs=1e-12)


def test_unseen_tokens_do_not_inflate_minority_class_under_imbalance() -> None:
    nb = NaiveBayes(("no", "yes"), feature_groups=("g1", "g2", "g3"), half_life=None)
    for i in range(90):
        nb.update(f"n{i}", {"g1": [f"seen_n{i}"], "g2": ["common"], "g3": ["x"]}, "no", at=float(i))
    for i in range(10):
        nb.update(
            f"y{i}",
            {"g1": [f"seen_y{i}"], "g2": ["rare"], "g3": ["y"]},
            "yes",
            at=float(90 + i),
        )

    prior = nb.prior_probabilities(at=100.0)
    pred = nb.predict(
        "brand_new",
        {"g1": ["never_seen_1"], "g2": ["never_seen_2", "never_seen_3"], "g3": ["never_seen_4"]},
        at=100.0,
    )
    assert pred.probabilities["no"] == pytest.approx(prior["no"], abs=1e-12)
    assert pred.probabilities["yes"] == pytest.approx(prior["yes"], abs=1e-12)
    assert pred.contributions == {"g1": 0.0, "g2": 0.0, "g3": 0.0}


def test_long_multi_token_group_does_not_shout_over_single_token_group() -> None:
    nb = NaiveBayes(("no", "yes"), feature_groups=("g_key", "g_words"), half_life=None)
    for i in range(10):
        nb.update(f"y{i}", {"g_key": ["k_no"], "g_words": [f"w{j}" for j in range(30)]}, "yes", i)
    for i in range(10, 20):
        nb.update(f"n{i}", {"g_key": ["k_no"], "g_words": ["other"]}, "no", float(i))
    for i in range(20, 30):
        nb.update(f"n2_{i}", {"g_key": ["k_no"], "g_words": ["other2"]}, "no", float(i))

    short_pred = nb.predict("p1", {"g_key": ["k_no"], "g_words": ["w0"]}, at=31.0)
    long_pred = nb.predict(
        "p2",
        {"g_key": ["k_no"], "g_words": [f"w{j}" for j in range(30)]},
        at=31.0,
    )
    assert short_pred.probabilities == pytest.approx(long_pred.probabilities, abs=1e-12)
    assert short_pred.margin == pytest.approx(long_pred.margin, abs=1e-12)
    assert short_pred.contributions == pytest.approx(long_pred.contributions, abs=1e-12)


def test_growing_vocabulary_in_one_group_never_dilutes_other_groups() -> None:
    nb_small = NaiveBayes(("no", "yes"), feature_groups=("g_key", "g_text"), half_life=10.0 * DAY)
    nb_huge = NaiveBayes(("no", "yes"), feature_groups=("g_key", "g_text"), half_life=10.0 * DAY)

    for i in range(40):
        t = float(i) * DAY
        outcome = "yes" if i % 4 == 0 else "no"
        key = "k_hot" if outcome == "yes" else "k_cold"
        nb_small.update(f"s{i}", {"g_key": [key], "g_text": ["t0"]}, outcome, at=t)
        huge_tokens = [f"tok_{i}_{j}" for j in range(60)]
        nb_huge.update(f"h{i}", {"g_key": [key], "g_text": huge_tokens}, outcome, at=t)

    probe_t = 41.0 * DAY
    p_small = nb_small.predict("p", {"g_key": ["k_hot"], "g_text": ["unseen"]}, at=probe_t)
    p_huge = nb_huge.predict("p", {"g_key": ["k_hot"], "g_text": ["unseen"]}, at=probe_t)
    assert p_small.probabilities == pytest.approx(p_huge.probabilities, abs=1e-12)
    assert p_small.contributions["g_key"] == pytest.approx(p_huge.contributions["g_key"], abs=1e-12)


def test_explicit_absent_values_learn_from_empty_and_missing_groups() -> None:
    nb = NaiveBayes(("no", "yes"), feature_groups=("g_flag",), half_life=None, group_prior=1.0)
    for i in range(15):
        nb.update(f"p{i}", {"g_flag": ["set"]}, "no", at=float(i))
    for i in range(15, 30):
        # Alternate empty list and omitted key: both map to explicit ABSENT.
        groups = {"g_flag": []} if i % 2 == 0 else {}
        nb.update(f"a{i}", groups, "yes", at=float(i))

    pred_empty = nb.predict("q1", {"g_flag": []}, at=31.0)
    pred_missing = nb.predict("q2", {}, at=31.0)
    pred_present = nb.predict("q3", {"g_flag": ["set"]}, at=31.0)

    assert pred_empty.probabilities == pytest.approx(pred_missing.probabilities, abs=1e-12)
    assert pred_empty.probabilities["yes"] > 0.85
    assert pred_present.probabilities["no"] > 0.85
    assert pred_empty.contributions["g_flag"] > 0.0


def test_wall_clock_decay_scales_all_counts_identically_and_predict_is_read_only() -> None:
    nb = NaiveBayes(("no", "yes"), feature_groups=("g",), half_life=10.0 * DAY, class_prior=1.0)
    for i in range(8):
        nb.update(f"e{i}", {"g": ["k"]}, "yes", at=0.0)
    nb.update("e_no", {"g": ["other"]}, "no", at=0.0)

    p0 = nb.predict("probe", {"g": ["k"]}, at=0.0)
    p1 = nb.predict("probe", {"g": ["k"]}, at=10.0 * DAY)
    p2 = nb.predict("probe", {"g": ["k"]}, at=20.0 * DAY)
    # Predict must not mutate state: calling at 0.0 again returns identical evidence & probs.
    p0_again = nb.predict("probe", {"g": ["k"]}, at=0.0)

    assert p0.evidence == pytest.approx(8.0)
    assert p1.evidence == pytest.approx(4.0)
    assert p2.evidence == pytest.approx(2.0)
    assert p0_again == p0
    # As counts decay toward zero, posterior shrinks back toward uniform.
    assert p0.probabilities["yes"] > p1.probabilities["yes"] > p2.probabilities["yes"] > 0.5


def test_hand_checked_single_group_formula_and_no_correction_weight() -> None:
    sig = inspect.signature(NaiveBayes.update)
    assert "weight" not in sig.parameters

    nb = NaiveBayes(
        ("no", "yes"), feature_groups=("g",), half_life=None, class_prior=2.0, group_prior=4.0
    )
    nb.update("e1", {"g": ["k"]}, "yes", at=1.0, exposure=5.0)
    nb.update("e2", {"g": ["k"]}, "no", at=2.0)
    nb.update("e3", {"g": ["other"]}, "no", at=3.0)

    # Class counts: no=2, yes=1; class_prior=2.0 -> per_class=1.0; denom=5.0
    pi_no, pi_yes = 3.0 / 5.0, 2.0 / 5.0
    # Token "k": m_no=1, m_yes=1, m_tot=2; group_prior=4.0; denom=6.0
    p_no = (1.0 + 4.0 * pi_no) / 6.0
    p_yes = (1.0 + 4.0 * pi_yes) / 6.0

    pred = nb.predict("probe", {"g": ["k"]}, at=4.0)
    assert pred.probabilities["no"] == pytest.approx(p_no, abs=1e-12)
    assert pred.probabilities["yes"] == pytest.approx(p_yes, abs=1e-12)
    assert pred.margin == pytest.approx(math.log(p_no / p_yes), abs=1e-12)


def test_validation_rejects_bad_times_actions_and_outcomes() -> None:
    with pytest.raises(ValueError, match="at least two"):
        NaiveBayes(("only_one",))
    with pytest.raises(ValueError, match="unique"):
        NaiveBayes(("a", "a"))
    with pytest.raises(ValueError, match="half_life"):
        NaiveBayes(("a", "b"), half_life=0.0)

    nb = NaiveBayes(("a", "b"))
    nb.update("e1", {"g": ["x"]}, "a", at=10.0)
    with pytest.raises(ValueError, match="unknown outcome"):
        nb.update("e2", {"g": ["x"]}, "c", at=11.0)
    with pytest.raises(ValueError, match="precedes"):
        nb.update("e2", {"g": ["x"]}, "a", at=9.0)
    with pytest.raises(ValueError, match="precedes"):
        nb.predict("e2", {"g": ["x"]}, at=9.0)


def test_per_group_prior_mapping_and_dynamic_groups() -> None:
    nb = NaiveBayes(
        ("no", "yes"),
        half_life=None,
        group_prior={"g_strong": 1.0, "g_weak": 20.0},
    )
    for i in range(6):
        nb.update(f"y{i}", {"g_strong": ["hit"], "g_weak": ["hit"]}, "yes", at=float(i))
    for i in range(6, 12):
        nb.update(f"n{i}", {"g_strong": ["miss"], "g_weak": ["miss"]}, "no", at=float(i))

    pred = nb.predict("p", {"g_strong": ["hit"], "g_weak": ["hit"]}, at=13.0)
    assert pred.contributions["g_strong"] > pred.contributions["g_weak"] > 0.0
    prior_term = nb.prior_margin(13.0, "yes", "no")
    assert prior_term + sum(pred.contributions.values()) == pytest.approx(pred.margin, abs=1e-12)


def test_temperature_cools_evidence_only_and_preserves_prior_and_contribution_sum() -> None:
    nb_hot = NaiveBayes(("no", "yes"), feature_groups=("g1", "g2"), half_life=None, temperature=1.0)
    nb_cool = NaiveBayes(
        ("no", "yes"), feature_groups=("g1", "g2"), half_life=None, temperature=2.5
    )
    # 90% "no", 10% "yes" so prior is strongly skewed; verify temperature leaves prior untouched.
    for i in range(9):
        nb_hot.update(f"n{i}", {"g1": ["c"], "g2": ["d"]}, "no", at=float(i))
        nb_cool.update(f"n{i}", {"g1": ["c"], "g2": ["d"]}, "no", at=float(i))
    nb_hot.update("y0", {"g1": ["a"], "g2": ["b"]}, "yes", at=9.0)
    nb_cool.update("y0", {"g1": ["a"], "g2": ["b"]}, "yes", at=9.0)

    # On completely unseen tokens (zero evidence), both temperatures match the exact prior.
    p_unseen_hot = nb_hot.predict("u", {"g1": ["u1"], "g2": ["u2"]}, at=10.0)
    p_unseen_cool = nb_cool.predict("u", {"g1": ["u1"], "g2": ["u2"]}, at=10.0)
    assert p_unseen_cool.probabilities == pytest.approx(p_unseen_hot.probabilities, abs=1e-12)
    assert nb_cool.prior_margin(10.0, "no", "yes") == pytest.approx(
        nb_hot.prior_margin(10.0, "no", "yes"), abs=1e-12
    )

    # On seen evidence, temperature scales contributions only; margin = prior_margin + sum(contrib).
    p_hot = nb_hot.predict("p", {"g1": ["a"], "g2": ["b"]}, at=10.0)
    p_cool = nb_cool.predict("p", {"g1": ["a"], "g2": ["b"]}, at=10.0)
    assert p_hot.probabilities["yes"] > p_cool.probabilities["yes"]
    ranked = sorted(("no", "yes"), key=lambda a: (-p_cool.probabilities[a], a))
    prior_term = nb_cool.prior_margin(10.0, ranked[0], ranked[1])
    assert prior_term + sum(p_cool.contributions.values()) == pytest.approx(
        p_cool.margin, abs=1e-12
    )
