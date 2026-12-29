"""Unit tests for decayed OverallRate and PerKeyRate baselines (FR-018)."""

from __future__ import annotations

import pytest

from ypka.learn import DAY, NaiveBayes, OverallRate, PerKeyRate


def test_overall_rate_decays_and_tracks_global_distribution() -> None:
    base = OverallRate(("no", "yes"), half_life=10.0 * DAY, class_prior=2.0)
    for i in range(4):
        base.update(f"e{i}", {"k": ["x"]}, "yes", at=0.0)
    p0 = base.predict("p", {"k": ["x"]}, at=0.0)
    # (4 + 1) / (4 + 2) = 5/6
    assert p0.probabilities["yes"] == pytest.approx(5.0 / 6.0)
    assert p0.evidence == pytest.approx(4.0)
    assert p0.contributions == {"k": 0.0}

    # After 1 half-life: count=2 -> (2 + 1) / (2 + 2) = 3/4
    p1 = base.predict("p", {"k": ["x"]}, at=10.0 * DAY)
    assert p1.probabilities["yes"] == pytest.approx(3.0 / 4.0)
    assert p1.evidence == pytest.approx(2.0)


def test_per_key_rate_matches_single_group_naive_bayes_exactly() -> None:
    actions = ("act", "hold", "file")
    base = PerKeyRate(
        actions,
        key_group="owner",
        half_life=20.0 * DAY,
        class_prior=1.5,
        key_prior=3.0,
    )
    nb = NaiveBayes(
        actions,
        feature_groups=("owner",),
        half_life=20.0 * DAY,
        class_prior=1.5,
        group_prior=3.0,
    )

    events = [
        ("e1", {"owner": ["o1"], "extra": ["ignored"]}, "act", 1.0 * DAY),
        ("e2", {"owner": ["o1"]}, "act", 3.0 * DAY),
        ("e3", {"owner": ["o2"]}, "file", 5.0 * DAY),
        ("e4", {"owner": []}, "hold", 9.0 * DAY),
        ("e5", {"owner": ["o1"]}, "hold", 12.0 * DAY),
    ]
    for eid, groups, outcome, at in events:
        base.update(eid, groups, outcome, at)
        nb.update(eid, groups, outcome, at)

    for probe in ({"owner": ["o1"]}, {"owner": ["o2"]}, {"owner": ["unseen"]}, {}):
        p_base = base.predict("probe", probe, at=15.0 * DAY)
        p_nb = nb.predict("probe", probe, at=15.0 * DAY)
        assert p_base.probabilities == pytest.approx(p_nb.probabilities, abs=1e-12)
        assert p_base.margin == pytest.approx(p_nb.margin, abs=1e-12)
        assert p_base.contributions["owner"] == pytest.approx(
            p_nb.contributions["owner"], abs=1e-12
        )


def test_per_key_rate_falls_back_to_overall_for_unseen_key() -> None:
    overall = OverallRate(("no", "yes"), half_life=30.0 * DAY, class_prior=1.0)
    per_key = PerKeyRate(("no", "yes"), key_group="k", half_life=30.0 * DAY, class_prior=1.0)
    for i in range(10):
        outcome = "yes" if i < 2 else "no"
        overall.update(f"e{i}", {"k": ["known"]}, outcome, at=float(i) * DAY)
        per_key.update(f"e{i}", {"k": ["known"]}, outcome, at=float(i) * DAY)

    p_overall = overall.predict("u", {"k": ["brand_new"]}, at=11.0 * DAY)
    p_key = per_key.predict("u", {"k": ["brand_new"]}, at=11.0 * DAY)
    assert p_key.probabilities == pytest.approx(p_overall.probabilities, abs=1e-12)
    assert p_key.contributions == {"k": pytest.approx(0.0, abs=1e-12)}
