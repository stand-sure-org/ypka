"""Event-time evaluation, leak detection, FR-020 tuning split, and replay tests."""

from __future__ import annotations

import pytest

from tests.learn.synthetic import (
    make_drift_stream,
    make_key_only_stream,
    make_multi_cue_binary_stream,
    make_multi_cue_multiclass_stream,
)
from ypka.learn import (
    DAY,
    Example,
    KeyConfig,
    LearnerConfig,
    NaiveBayes,
    OverallConfig,
    Prediction,
    ScoredPrediction,
    ablate_groups,
    group_ablation_delta,
    pr_auc,
    replay,
    tune_and_evaluate,
    week_bootstrap_improvement,
)


def test_example_rejects_known_at_before_arrived() -> None:
    with pytest.raises(ValueError, match="known_at cannot precede arrived"):
        Example(entity="bad", groups={"k": ["a"]}, arrived=100.0, outcome="yes", known_at=99.0)


def test_event_time_queue_holds_labels_until_known_at() -> None:
    stream = [
        Example("e1", {"k": ["hot"]}, arrived=100.0, outcome="yes", known_at=200.0),
        Example("e2", {"k": ["hot"]}, arrived=150.0, outcome="no", known_at=250.0),
        Example("e3", {"k": ["hot"]}, arrived=200.0, outcome="yes", known_at=300.0),
    ]
    res = replay(NaiveBayes(("no", "yes"), feature_groups=("k",), half_life=None), stream)
    p1, p2, p3 = (s.prediction for s in res.scored)

    # Neither e1 nor e2 has reached known_at when e2 arrives -> both predict cold-start uniform.
    assert p1.probabilities["yes"] == pytest.approx(0.5)
    assert p2.probabilities["yes"] == pytest.approx(0.5)
    assert p2.evidence == pytest.approx(0.0)
    # By t=200, e1 is known ("yes"), while e2 (known_at=250) is still pending.
    assert p3.probabilities["yes"] > 0.5
    assert p3.evidence == pytest.approx(1.0)


def test_planted_future_leak_cannot_affect_earlier_predictions() -> None:
    stream = make_multi_cue_binary_stream(weeks=8, per_week=20, seed=11)
    cutoff = stream[len(stream) // 2].arrived

    flipped = [
        Example(
            entity=ex.entity,
            groups=ex.groups,
            arrived=ex.arrived,
            outcome=(
                ("quiet" if ex.outcome == "act" else "act")
                if (ex.outcome is not None and ex.known_at is not None and ex.known_at > cutoff)
                else ex.outcome
            ),
            known_at=ex.known_at,
            exposure=ex.exposure,
        )
        for ex in stream
    ]

    r_orig = replay(NaiveBayes(("quiet", "act")), stream)
    r_flip = replay(NaiveBayes(("quiet", "act")), flipped)

    early_orig = [s.prediction for s in r_orig.scored if s.arrived <= cutoff]
    early_flip = [s.prediction for s in r_flip.scored if s.arrived <= cutoff]
    assert early_orig
    assert early_orig == early_flip


def test_planted_premature_update_leak_differs_from_event_time_replay() -> None:
    """Prove naive arrival-time updating leaks delayed labels while event-time replay does not."""
    stream = [
        Example(
            entity=f"b{i}",
            groups={"k": ["burst"]},
            arrived=float(i) * 60.0,
            outcome="yes",
            known_at=float(i) * 60.0 + 7.0 * DAY,
        )
        for i in range(20)
    ]

    honest = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), stream)
    # Naive leaky loop updates immediately at arrived, leaking labels that are 7 days in the future.
    leaky_learner = NaiveBayes(("no", "yes"), feature_groups=("k",))
    leaky_probs = []
    for ex in stream:
        prob = leaky_learner.predict(ex.entity, ex.groups, ex.arrived).probabilities["yes"]
        leaky_probs.append(prob)
        assert ex.outcome is not None
        leaky_learner.update(ex.entity, ex.groups, ex.outcome, ex.arrived)

    assert all(s.prediction.probabilities["yes"] == pytest.approx(0.5) for s in honest.scored)
    assert leaky_probs[-1] > 0.90


def test_tuning_split_ignores_post_split_outcomes_including_late_known_arrivals() -> None:
    stream = make_multi_cue_binary_stream(weeks=12, per_week=25, seed=31)
    t_min = min(e.arrived for e in stream)
    t_max = max(e.arrived for e in stream)
    split_at = t_min + 0.30 * (t_max - t_min)

    mutated = [
        Example(
            entity=ex.entity,
            groups=ex.groups,
            arrived=ex.arrived,
            outcome=(
                ("quiet" if ex.outcome == "act" else "act")
                if (ex.outcome is not None and ex.known_at is not None and ex.known_at > split_at)
                else ex.outcome
            ),
            known_at=ex.known_at,
            exposure=ex.exposure,
        )
        for ex in stream
    ]

    small_grid = (
        LearnerConfig(half_life=14.0 * DAY, group_prior=1.0, temperature=1.0),
        LearnerConfig(half_life=30.0 * DAY, group_prior=3.0, temperature=2.0),
    )
    small_overall = (
        OverallConfig(half_life=14.0 * DAY, class_prior=1.0),
        OverallConfig(half_life=90.0 * DAY, class_prior=2.0),
    )
    small_key = (
        KeyConfig(half_life=14.0 * DAY, key_prior=2.0),
        KeyConfig(half_life=90.0 * DAY, key_prior=5.0),
    )
    rep_a = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic", "flag", "slot"),
        grid=small_grid,
        overall_grid=small_overall,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=200,
    )
    rep_b = tune_and_evaluate(
        mutated,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic", "flag", "slot"),
        grid=small_grid,
        overall_grid=small_overall,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=200,
    )

    assert rep_a.chosen_config == rep_b.chosen_config
    assert rep_a.chosen_overall_config == rep_b.chosen_overall_config
    assert rep_a.chosen_key_config == rep_b.chosen_key_config
    assert rep_a.tune_threshold == rep_b.tune_threshold
    assert rep_a.overall_tune_threshold == rep_b.overall_tune_threshold
    assert rep_a.key_tune_threshold == rep_b.key_tune_threshold


def test_censored_examples_are_counted_and_never_learned_from() -> None:
    stream = [
        Example("c1", {"k": ["x"]}, arrived=1.0, outcome=None, known_at=None),
        Example("c2", {"k": ["x"]}, arrived=2.0, outcome=None, known_at=None),
        Example("l1", {"k": ["x"]}, arrived=3.0, outcome="yes", known_at=4.0),
    ]
    res = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), stream)
    assert res.total_examples == 3
    assert res.censored == 2
    assert len(res.scored) == 1
    assert res.scored[0].prediction.evidence == pytest.approx(0.0)


def test_multi_cue_binary_stream_passes_nfr001_nfr002_and_nfr003() -> None:
    stream = make_multi_cue_binary_stream(weeks=24, per_week=40, seed=42)
    groups = ("key", "topic", "flag", "slot")
    report = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=groups,
        positive_action="act",
        bootstrap_resamples=400,
        seed=42,
    )

    assert report.better_baseline == "key"
    assert report.passes_log_loss_bar, f"expected NFR-001 pass, got {report.vs_better_baseline}"
    assert report.vs_better_baseline.estimate >= 0.05
    assert report.vs_better_baseline.low > 0.0
    assert report.vs_better_baseline.weeks >= 15

    assert report.passes_threshold_bar is True, (
        f"expected NFR-002 pass, got {report.test_threshold}"
    )
    assert report.test_threshold is not None
    assert report.test_threshold.precision >= 0.70
    assert report.test_threshold.recall >= 0.30
    assert report.better_baseline_test_threshold is not None
    assert report.model_pr_auc is not None
    assert report.better_baseline_pr_auc is not None
    assert report.overall_pr_auc is not None
    assert report.key_pr_auc is not None
    assert report.model_pr_auc > report.better_baseline_pr_auc > report.overall_pr_auc

    # NFR-003: removing primary key group OR removing all other groups each worsens log loss >= 2%.
    cfg = report.chosen_config
    no_key = replay(
        NaiveBayes(
            ("quiet", "act"),
            feature_groups=("topic", "flag", "slot"),
            half_life=cfg.half_life,
            group_prior=cfg.group_prior,
            temperature=cfg.temperature,
        ),
        ablate_groups(stream, drop=("key",)),
        score_from=report.split_at,
    )
    only_key = replay(
        NaiveBayes(
            ("quiet", "act"),
            feature_groups=("key",),
            half_life=cfg.half_life,
            group_prior=cfg.group_prior,
            temperature=cfg.temperature,
        ),
        ablate_groups(stream, drop=("topic", "flag", "slot")),
        score_from=report.split_at,
    )
    assert group_ablation_delta(report.model, no_key) >= 0.02
    assert group_ablation_delta(report.model, only_key) >= 0.02


def test_multi_cue_four_action_stream_passes_log_loss_bar() -> None:
    stream = make_multi_cue_multiclass_stream(weeks=24, per_week=45, seed=7)
    report = tune_and_evaluate(
        stream,
        ("act", "hold", "file", "skip"),
        key_group="key",
        feature_groups=("key", "cue", "band"),
        positive_action="act",
        bootstrap_resamples=400,
        seed=7,
    )
    assert report.passes_log_loss_bar
    assert report.vs_better_baseline.estimate >= 0.05
    assert report.vs_better_baseline.low > 0.0
    assert report.model.mean_brier < report.key_baseline.mean_brier


def test_key_only_stream_does_not_beat_per_key_baseline() -> None:
    stream = make_key_only_stream(weeks=24, per_week=40, seed=19)
    report = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic", "flag", "slot"),
        positive_action="act",
        bootstrap_resamples=400,
        seed=19,
    )
    assert report.better_baseline == "key"
    assert not report.passes_log_loss_bar
    assert report.vs_better_baseline.estimate < 0.05


def test_wall_clock_decay_beats_no_decay_after_drift() -> None:
    stream, midpoint = make_drift_stream(weeks=24, per_week=35, seed=101)
    decayed = replay(
        NaiveBayes(("quiet", "act"), feature_groups=("key", "cue"), half_life=14.0 * DAY),
        stream,
        score_from=midpoint,
    )
    static = replay(
        NaiveBayes(("quiet", "act"), feature_groups=("key", "cue"), half_life=None),
        stream,
        score_from=midpoint,
    )
    interval = week_bootstrap_improvement(decayed.scored, static.scored, resamples=400, seed=101)
    assert interval.estimate >= 0.15
    assert interval.low > 0.0


def test_replay_handles_unsorted_input_and_custom_learner_protocol() -> None:
    from ypka.learn import Groups, Prediction

    class UniformLearner:
        def __init__(self, actions: tuple[str, ...]) -> None:
            self._actions = actions
            self.updates: list[tuple[str, float]] = []

        @property
        def actions(self) -> tuple[str, ...]:
            return self._actions

        def predict(self, entity: str, groups: Groups, at: float) -> Prediction:
            del entity, groups, at
            p = 1.0 / len(self._actions)
            return Prediction(
                probabilities={a: p for a in self._actions},
                margin=0.0,
                evidence=0.0,
                contributions={},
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
            del groups, outcome, exposure
            self.updates.append((entity, at))

    ordered = [
        Example("e1", {"k": ["a"]}, arrived=10.0, outcome="yes", known_at=20.0),
        Example("e2", {"k": ["a"]}, arrived=15.0, outcome="no", known_at=25.0),
        Example("e3", {"k": ["a"]}, arrived=30.0, outcome="yes", known_at=40.0),
    ]
    shuffled = [ordered[2], ordered[0], ordered[1]]

    r_ord = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), ordered)
    r_shuf = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), shuffled)
    assert r_ord == r_shuf

    custom = UniformLearner(("no", "yes"))
    replay(custom, shuffled)
    assert custom.updates == [("e1", 20.0), ("e2", 25.0)]


def test_week_bootstrap_edge_cases() -> None:
    one = replay(
        NaiveBayes(("no", "yes")),
        [Example("e1", {"k": ["a"]}, arrived=100.0, outcome="yes", known_at=100.0)],
    )
    empty = week_bootstrap_improvement((), ())
    assert empty.weeks == 0

    single_week = week_bootstrap_improvement(one.scored, one.scored, resamples=50, seed=0)
    assert single_week.weeks == 1
    assert single_week.estimate == pytest.approx(0.0)
    assert single_week.low == pytest.approx(0.0)
    assert single_week.high == pytest.approx(0.0)

    other = replay(
        NaiveBayes(("no", "yes")),
        [Example("e2", {"k": ["a"]}, arrived=100.0, outcome="yes", known_at=100.0)],
    )
    with pytest.raises(ValueError, match="aligned"):
        week_bootstrap_improvement(one.scored, other.scored)


def test_pr_auc_handles_perfect_constant_and_empty_positives() -> None:
    import math

    def _scored(prob_pos: float, outcome: str, idx: int) -> ScoredPrediction:
        pred = Prediction(
            probabilities={"no": 1.0 - prob_pos, "yes": prob_pos},
            margin=0.0,
            evidence=1.0,
            contributions={},
        )
        return ScoredPrediction(f"e{idx}", float(idx), outcome, float(idx), pred, 0.1, 0.1)

    perfect = [_scored(0.9, "yes", 1), _scored(0.8, "yes", 2), _scored(0.2, "no", 3)]
    assert pr_auc(perfect, "yes") == pytest.approx(1.0)

    constant = [
        _scored(0.5, "yes", 1),
        _scored(0.5, "no", 2),
        _scored(0.5, "no", 3),
        _scored(0.5, "no", 4),
    ]
    assert pr_auc(constant, "yes") == pytest.approx(0.25)

    no_pos = [_scored(0.4, "no", 1), _scored(0.2, "no", 2)]
    assert math.isnan(pr_auc(no_pos, "yes"))


def test_temperature_rescaling_matches_direct_replay() -> None:
    from ypka.learn.eval import _rescale_result

    stream = make_multi_cue_binary_stream(weeks=6, per_week=20, seed=5)
    base = replay(NaiveBayes(("quiet", "act"), temperature=1.0), stream)
    direct = replay(NaiveBayes(("quiet", "act"), temperature=2.5), stream)
    rescaled = _rescale_result(base, 2.5)
    assert rescaled.mean_log_loss == pytest.approx(direct.mean_log_loss, abs=1e-11)
    assert rescaled.mean_brier == pytest.approx(direct.mean_brier, abs=1e-11)
