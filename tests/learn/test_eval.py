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
    Settings,
    TunedThreshold,
    ablate_groups,
    evaluate,
    group_ablation_delta,
    pr_auc,
    replay,
    slice_report,
    slice_scores,
    tune,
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


def test_temperature_rescaling_matches_direct_replay_without_eps_clamping() -> None:
    """Verify cached temperature rescaling matches direct NaiveBayes even at extreme log-odds."""
    from ypka.learn.eval import _replay_nb_parts, _result_at_temperature

    # Build 6 strongly predictive groups whose combined T=1.0 log-odds exceed 50 (p << 1e-15).
    groups_all = ("g1", "g2", "g3", "g4", "g5", "g6")
    stream: list[Example] = []
    for i in range(120):
        is_pos = i % 10 == 0
        tok = "hot" if is_pos else "cold"
        stream.append(
            Example(
                entity=f"x{i:03d}",
                groups={g: [tok] for g in groups_all},
                arrived=float(i) * DAY,
                outcome="yes" if is_pos else "no",
                known_at=float(i) * DAY,
            )
        )
    # Surprise positive with all "cold" cues: T=1.0 p(yes) is far below 1e-15.
    stream.append(
        Example(
            entity="surprise",
            groups={g: ["cold"] for g in groups_all},
            arrived=121.0 * DAY,
            outcome="yes",
            known_at=121.0 * DAY,
        )
    )

    cached = _replay_nb_parts(
        NaiveBayes(("no", "yes"), feature_groups=groups_all, half_life=None, group_prior=0.5),
        stream,
    )
    rescaled = _result_at_temperature(cached, 3.0)
    direct = replay(
        NaiveBayes(
            ("no", "yes"),
            feature_groups=groups_all,
            half_life=None,
            group_prior=0.5,
            temperature=3.0,
        ),
        stream,
    )
    assert rescaled.scored[-1].log_loss == pytest.approx(direct.scored[-1].log_loss, abs=1e-12)
    assert rescaled.mean_log_loss == pytest.approx(direct.mean_log_loss, abs=1e-12)
    assert rescaled.mean_brier == pytest.approx(direct.mean_brier, abs=1e-12)


def test_evidence_only_temperature_beats_overall_on_rare_correlated_groups() -> None:
    """Regression test for Round 4 #1: 10% positives with one signal copied into 4 groups."""
    import random

    from ypka.learn import OverallRate

    rng = random.Random(123)  # noqa: S311 - deterministic invented data
    groups = ("g1", "g2", "g3", "g4")
    stream: list[Example] = []
    for i in range(2000):
        sig = "hot" if rng.random() < 0.15 else "cold"
        p_pos = 0.55 if sig == "hot" else 0.02
        outcome = "yes" if rng.random() < p_pos else "no"
        stream.append(
            Example(
                entity=f"c{i:04d}",
                groups={g: [sig] for g in groups},
                arrived=float(i) * 3600.0,
                outcome=outcome,
                known_at=float(i) * 3600.0,
            )
        )

    overall = replay(OverallRate(("no", "yes"), half_life=None), stream)
    nb_t1 = replay(
        NaiveBayes(("no", "yes"), feature_groups=groups, half_life=None, temperature=1.0),
        stream,
    )
    nb_t4 = replay(
        NaiveBayes(("no", "yes"), feature_groups=groups, half_life=None, temperature=4.0),
        stream,
    )
    # T=1 over-counts the 4 identical copies and loses to OverallRate; evidence-only T=4 wins.
    assert nb_t1.mean_log_loss > overall.mean_log_loss
    assert nb_t4.mean_log_loss < overall.mean_log_loss * 0.85


def test_tune_window_excludes_right_censored_horizon_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test for Round 4 #2: trailing horizon before split_at must not be scored."""
    import random

    import ypka.learn.eval as eval_mod

    rng = random.Random(77)  # noqa: S311 - deterministic invented data
    t0 = 1_700_000_000.0
    horizon = 7.0 * DAY
    span = 100.0 * DAY
    split_at = t0 + 0.30 * span  # 30 days

    # 10% positives known in 0.5 days; 90% negatives known at +7 days.
    stream: list[Example] = []
    for i in range(600):
        arrived = t0 + (i / 600.0) * span
        is_pos = rng.random() < 0.10
        outcome = "act" if is_pos else "quiet"
        known_at = arrived + (0.5 * DAY if is_pos else horizon)
        stream.append(
            Example(
                entity=f"rc{i:04d}",
                groups={"key": [f"k{i % 6}"], "cue": ["a" if is_pos else "b"]},
                arrived=arrived,
                outcome=outcome,
                known_at=known_at,
            )
        )

    pre_split = [ex for ex in stream if ex.arrived < split_at]
    small_grid = (LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),)
    small_ov = (OverallConfig(half_life=30.0 * DAY),)
    small_key = (KeyConfig(half_life=30.0 * DAY, key_prior=2.0),)

    # Spy on the exact scoring window passed by tune() to replay() and _replay_nb_parts().
    observed_windows: list[tuple[float | None, float | None]] = []
    orig_replay = eval_mod.replay
    orig_nb_parts = eval_mod._replay_nb_parts

    def spy_replay(*args, **kwargs):
        observed_windows.append((kwargs.get("score_from"), kwargs.get("score_until")))
        return orig_replay(*args, **kwargs)

    def spy_nb_parts(*args, **kwargs):
        observed_windows.append((kwargs.get("score_from"), kwargs.get("score_until")))
        return orig_nb_parts(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(eval_mod, "replay", spy_replay)
        m.setattr(eval_mod, "_replay_nb_parts", spy_nb_parts)
        windowed = tune(
            pre_split,
            ("quiet", "act"),
            key_group="key",
            split_at=split_at,
            feature_groups=("key", "cue"),
            grid=small_grid,
            overall_grid=small_ov,
            key_grid=small_key,
            positive_action="act",
        )

    assert observed_windows
    for win_from, win_until in observed_windows:
        assert win_from == pytest.approx(t0 + 2.0 * horizon)
        assert win_until == pytest.approx(split_at - horizon)

    # Disabling the window inside tune() includes the 100%-positive trailing tail and changes
    # the tuning threshold metrics.
    with monkeypatch.context() as m:
        m.setattr(eval_mod, "_tune_score_window", lambda *_a, **_kw: (None, None))
        unwindowed = tune(
            pre_split,
            ("quiet", "act"),
            key_group="key",
            split_at=split_at,
            feature_groups=("key", "cue"),
            grid=small_grid,
            overall_grid=small_ov,
            key_grid=small_key,
            positive_action="act",
        )
    assert windowed.tune_threshold != unwindowed.tune_threshold


def test_select_threshold_matches_precision_recall_at_and_handles_ties() -> None:
    from ypka.learn import precision_recall_at, select_threshold

    stream = make_multi_cue_binary_stream(weeks=12, per_week=25, seed=9)
    res = replay(NaiveBayes(("quiet", "act")), stream)
    chosen = select_threshold(res.scored, "act", min_precision=0.70, min_recall=0.30)
    rechecked = precision_recall_at(res.scored, "act", chosen.threshold)
    assert chosen == rechecked


def test_replay_tie_breaks_equal_arrivals_by_entity() -> None:
    a = Example("e_a", {"k": ["same"]}, arrived=100.0, outcome="yes", known_at=100.0)
    b = Example("e_b", {"k": ["same"]}, arrived=100.0, outcome="no", known_at=100.0)
    c = Example("e_c", {"k": ["same"]}, arrived=101.0, outcome="yes", known_at=101.0)
    r1 = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), [a, b, c])
    r2 = replay(NaiveBayes(("no", "yes"), feature_groups=("k",)), [b, a, c])
    assert r1 == r2


def test_split_tune_and_evaluate_matches_combined_and_json_roundtrip_has_no_counts() -> None:
    import json

    stream = make_multi_cue_binary_stream(weeks=24, per_week=40, seed=42)
    groups = ("key", "topic", "flag", "slot")
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)
    pre_split = [ex for ex in stream if ex.arrived < split_at]

    settings = tune(
        pre_split,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        feature_groups=groups,
        positive_action="act",
    )
    assert settings.positive_action == "act"
    assert settings.feature_groups == groups
    assert settings.tune_threshold is not None
    assert settings.overall_tune_threshold is not None
    assert settings.key_tune_threshold is not None

    raw_json = settings.to_json()
    doc = json.loads(raw_json)
    for forbidden_count_key in (
        "predicted_positive",
        "actual_positive",
        "true_positive",
        "total_examples",
        "count",
    ):
        assert forbidden_count_key not in raw_json, f"count field leaked: {forbidden_count_key}"
    assert doc["positive_action"] == "act"
    assert doc["feature_groups"] == list(groups)
    assert isinstance(doc["tune_threshold"]["met_bar"], bool)

    reloaded = Settings.from_json(raw_json)
    assert reloaded == settings

    from_split = evaluate(stream, reloaded, bootstrap_resamples=300, seed=42)
    combined = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=groups,
        positive_action="act",
        bootstrap_resamples=300,
        seed=42,
    )
    assert from_split == combined


def test_tune_refuses_post_split_arrivals_and_ignores_post_split_known_at() -> None:
    stream = make_multi_cue_binary_stream(weeks=12, per_week=25, seed=31)
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)

    with pytest.raises(ValueError, match="strictly before split_at"):
        tune(stream, ("quiet", "act"), key_group="key", split_at=split_at)

    boundary = Example(
        "at_split", {"key": ["k0"]}, arrived=split_at, outcome="act", known_at=split_at
    )
    with pytest.raises(ValueError, match="strictly before split_at"):
        tune([boundary], ("quiet", "act"), key_group="key", split_at=split_at)

    pre_split = [ex for ex in stream if ex.arrived < split_at]
    mutated_pre = [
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
        for ex in pre_split
    ]
    small_grid = (LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),)
    small_ov = (OverallConfig(half_life=30.0 * DAY),)
    small_key = (KeyConfig(half_life=30.0 * DAY, key_prior=2.0),)
    s1 = tune(
        pre_split,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
    )
    s2 = tune(
        mutated_pre,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
    )
    assert s1 == s2


def test_evaluate_refuses_mismatched_feature_groups() -> None:
    stream = make_multi_cue_binary_stream(weeks=12, per_week=25, seed=31)
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)
    pre_split = [ex for ex in stream if ex.arrived < split_at]

    small_grid = (LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),)
    small_ov = (OverallConfig(half_life=30.0 * DAY),)
    small_key = (KeyConfig(half_life=30.0 * DAY, key_prior=2.0),)

    full_settings = tune(
        pre_split,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        feature_groups=("key", "topic", "flag", "slot"),
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
    )
    ablated = ablate_groups(stream, drop=("key",))
    with pytest.raises(ValueError, match="feature groups"):
        evaluate(ablated, full_settings, bootstrap_resamples=50)

    ablated_pre = [ex for ex in ablated if ex.arrived < split_at]
    ablated_settings = tune(
        ablated_pre,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
    )
    assert ablated_settings.feature_groups == ("flag", "slot", "topic")
    with pytest.raises(ValueError, match="feature groups"):
        evaluate(stream, ablated_settings, bootstrap_resamples=50)


def test_slice_report_groups_by_entity_function() -> None:
    stream = make_multi_cue_binary_stream(weeks=24, per_week=40, seed=42)
    report = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic", "flag", "slot"),
        positive_action="act",
        bootstrap_resamples=200,
        seed=42,
    )

    def partition(entity: str) -> str | None:
        num = int(entity[1:])
        if num % 10 == 0:
            return None
        return "even" if num % 2 == 0 else "odd"

    slices = slice_report(report, partition, bootstrap_resamples=200, seed=42)
    assert list(slices) == ["even", "odd"]
    skipped = sum(1 for s in report.model.scored if int(s.entity[1:]) % 10 == 0)
    assert slices["even"].count + slices["odd"].count + skipped == len(report.model.scored)

    for sl in slices.values():
        assert sl.model_log_loss < sl.baseline_log_loss
        assert sl.improvement.estimate > 0.05
        assert sl.improvement.low > 0.0
        assert sl.model_pr_auc is not None
        assert sl.baseline_pr_auc is not None
        assert sl.model_pr_auc > sl.baseline_pr_auc
        assert sl.model_threshold is not None
        assert sl.baseline_threshold is not None


def test_tune_and_evaluate_allows_late_appearing_group_when_feature_groups_is_none() -> None:
    """Regression test: a group first appearing after split_at must not raise."""
    stream = make_multi_cue_binary_stream(weeks=12, per_week=20, seed=55)
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)

    # Drop "slot" from pre-split examples so "slot" first appears after split_at.
    late_group_stream = [
        Example(
            entity=ex.entity,
            groups=(
                {g: v for g, v in ex.groups.items() if g != "slot"}
                if ex.arrived < split_at
                else ex.groups
            ),
            arrived=ex.arrived,
            outcome=ex.outcome,
            known_at=ex.known_at,
            exposure=ex.exposure,
        )
        for ex in stream
    ]
    small_grid = (LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),)
    small_ov = (OverallConfig(half_life=30.0 * DAY),)
    small_key = (KeyConfig(half_life=30.0 * DAY, key_prior=2.0),)

    rep_none = tune_and_evaluate(
        late_group_stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=None,
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=100,
        seed=55,
    )
    rep_explicit = tune_and_evaluate(
        late_group_stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("flag", "key", "slot", "topic"),
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=100,
        seed=55,
    )
    assert rep_none == rep_explicit
    assert len(rep_none.model.scored) > 0


def test_settings_from_dict_rejects_invalid_fields() -> None:
    import copy

    stream = make_multi_cue_binary_stream(weeks=12, per_week=20, seed=31)
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)
    pre_split = [ex for ex in stream if ex.arrived < split_at]
    base = tune(
        pre_split,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        grid=(LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),),
        overall_grid=(OverallConfig(half_life=30.0 * DAY),),
        key_grid=(KeyConfig(half_life=30.0 * DAY, key_prior=2.0),),
        positive_action="act",
    ).to_dict()

    # Empty feature_groups refused.
    bad = copy.deepcopy(base)
    bad["feature_groups"] = []
    with pytest.raises(ValueError, match="feature_groups"):
        Settings.from_dict(bad)

    # Empty key_group refused.
    bad = copy.deepcopy(base)
    bad["key_group"] = ""
    with pytest.raises(ValueError, match="key_group"):
        Settings.from_dict(bad)

    # Missing threshold when positive_action is set refused.
    bad = copy.deepcopy(base)
    bad["key_tune_threshold"] = None
    with pytest.raises(ValueError, match="tuned thresholds"):
        Settings.from_dict(bad)

    # Threshold action mismatching positive_action refused.
    bad = copy.deepcopy(base)
    bad["tune_threshold"]["action"] = "quiet"
    with pytest.raises(ValueError, match="threshold action"):
        Settings.from_dict(bad)

    # min_* outside [0, 1] refused.
    for field in ("min_precision", "min_recall", "min_log_loss_reduction"):
        bad = copy.deepcopy(base)
        bad[field] = 1.5
        with pytest.raises(ValueError, match=field):
            Settings.from_dict(bad)
        bad[field] = -0.1
        with pytest.raises(ValueError, match=field):
            Settings.from_dict(bad)

    # Non-null thresholds when positive_action is None refused.
    bad = copy.deepcopy(base)
    bad["positive_action"] = None
    with pytest.raises(ValueError, match="positive_action is null"):
        Settings.from_dict(bad)

    # key_group outside feature_groups IS allowed (needed for ablation dropping primary key group).
    ok_ablation = copy.deepcopy(base)
    ok_ablation["feature_groups"] = ["topic", "flag", "slot"]
    assert Settings.from_dict(ok_ablation).key_group == "key"

    # Missing required key raises ValueError, not KeyError.
    bad = copy.deepcopy(base)
    del bad["split_at"]
    with pytest.raises(ValueError, match="missing required key"):
        Settings.from_dict(bad)

    # Non-bool met_bar (e.g. string "false") is rejected.
    bad = copy.deepcopy(base)
    bad["tune_threshold"]["met_bar"] = "false"
    with pytest.raises(ValueError, match="met_bar must be a bool"):
        Settings.from_dict(bad)


def test_tuned_threshold_from_dict_rejects_bad_inputs() -> None:
    valid = {
        "action": "act",
        "threshold": 0.5,
        "precision": 0.8,
        "recall": 0.6,
        "coverage": 0.3,
        "met_bar": True,
    }
    assert TunedThreshold.from_dict(valid).met_bar is True

    with pytest.raises(ValueError, match="met_bar must be a bool"):
        TunedThreshold.from_dict({**valid, "met_bar": "false"})
    with pytest.raises(ValueError, match="met_bar must be a bool"):
        TunedThreshold.from_dict({**valid, "met_bar": 1})
    with pytest.raises(ValueError, match="missing required key"):
        TunedThreshold.from_dict({"action": "act"})
    with pytest.raises(ValueError, match="between 0 and 1"):
        TunedThreshold.from_dict({**valid, "precision": 1.2})
    with pytest.raises(ValueError, match="non-empty string"):
        TunedThreshold.from_dict({**valid, "action": ""})


def test_tune_and_evaluate_accepts_subset_and_superset_explicit_feature_groups() -> None:
    stream = make_multi_cue_binary_stream(weeks=12, per_week=20, seed=42)
    small_grid = (LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),)
    small_ov = (OverallConfig(half_life=30.0 * DAY),)
    small_key = (KeyConfig(half_life=30.0 * DAY, key_prior=2.0),)

    subset = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic"),
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=100,
        seed=42,
    )
    assert len(subset.model.scored) > 0

    superset = tune_and_evaluate(
        stream,
        ("quiet", "act"),
        key_group="key",
        feature_groups=("key", "topic", "flag", "slot", "never_present"),
        grid=small_grid,
        overall_grid=small_ov,
        key_grid=small_key,
        positive_action="act",
        bootstrap_resamples=100,
        seed=42,
    )
    assert len(superset.model.scored) > 0


def test_evaluate_with_positive_action_none_and_misaligned_slice_scores() -> None:
    stream = make_multi_cue_binary_stream(weeks=12, per_week=20, seed=42)
    t_min = min(ex.arrived for ex in stream)
    t_max = max(ex.arrived for ex in stream)
    split_at = t_min + 0.30 * (t_max - t_min)
    pre_split = [ex for ex in stream if ex.arrived < split_at]

    settings = tune(
        pre_split,
        ("quiet", "act"),
        key_group="key",
        split_at=split_at,
        grid=(LearnerConfig(half_life=30.0 * DAY, group_prior=2.0, temperature=1.0),),
        overall_grid=(OverallConfig(half_life=30.0 * DAY),),
        key_grid=(KeyConfig(half_life=30.0 * DAY, key_prior=2.0),),
        positive_action=None,
    )
    reloaded = Settings.from_json(settings.to_json())
    assert reloaded == settings
    report = evaluate(stream, reloaded, bootstrap_resamples=100, seed=42)
    assert report.tune_threshold is None
    assert report.test_threshold is None
    assert report.better_baseline_test_threshold is None
    assert report.model_pr_auc is None
    assert report.passes_threshold_bar is None

    # Misaligned slice_scores: length mismatch and entity mismatch both raise ValueError.
    with pytest.raises(ValueError, match="same length"):
        slice_scores(report.model.scored, report.model.scored[:-1], lambda e: e[:2])
    reversed_scored = tuple(reversed(report.model.scored))
    with pytest.raises(ValueError, match="aligned"):
        slice_scores(report.model.scored, reversed_scored, lambda e: e[:2])
