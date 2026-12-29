"""Group Shapley attribution diagnostic over the frozen E3 history run (PLAN E8).

Explains the frozen ``full`` learner on the whole 70% history period using exact 64-subset
Shapley values; never tunes hyperparameters, never changes model settings, and never touches
``history-settings.json``, ``history-started.json``, or ``history-result.json``.

stdout prints only NFR-010-safe relative shares, relative LOO/solo percentages, and rounded
rank/share agreement figures (no counts, no absolute log losses, no per-message output, and no
per-year or per-account figures). Full unrounded figures stay in an owner-only 0600 file.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ypka.digest.store import default_dir, private_dir
from ypka.email import history, index, labels
from ypka.email.features import load_key
from ypka.learn import eval as ev
from ypka.learn.shapley import (
    AgreementSummary,
    GroupShapleyReport,
    replay_loss_shapley,
    share_l1_distance,
)

RESULT_FILE = "history-attribution.json"


def run(files: history.Files, mail_index: Path) -> dict[str, Any]:
    """Run E8 group Shapley diagnostics using the frozen E3 settings. Never tunes."""
    private_dir(files.directory)
    if not files.settings.exists():
        raise history.Refused("there are no settings; run history tune and test first")
    if not files.started.exists():
        raise history.Refused("the history test has not run yet; run history test first")

    raw = files.settings.read_bytes()
    document = json.loads(raw)
    accounts = history._accounts(files)
    key = load_key(files.directory)
    if document["accounts"] != history._keyed(key, accounts):
        raise history.Refused("the accounts changed after tune")

    full_settings = ev.Settings.from_dict(document["settings"]["full"])
    split_at = full_settings.split_at
    found = history._examples(mail_index, accounts, key, document["now"])
    examples = [e for e in found.examples if e.arrived >= document["start"]]
    shape = history._shape(examples, split_at, key)
    if not history._close(document["mail"], shape):
        raise history.Refused("the mail changed after tune")

    report = replay_loss_shapley(
        examples,
        full_settings.actions,
        full_settings.feature_groups,
        target_action=labels.REPLIED,
        half_life=full_settings.learner.half_life,
        group_prior=full_settings.learner.group_prior,
        class_prior=full_settings.learner.class_prior,
        temperature=full_settings.learner.temperature,
        score_from=split_at,
    )
    if not files.result.exists():
        raise history.Refused("the history test left no result")
    scored = json.loads(files.result.read_text())["scores"]["full"]["log_loss"]
    if document["mail"] == shape and not math.isclose(report.full_log_loss, scored, rel_tol=1e-2):
        raise history.Refused("this is not the learner that the history test scored")
    settings_digest = history._digest(raw)
    public = history._finite(_public(report, settings_digest))
    details = {
        "public": public,
        "settings": settings_digest,
        "same_first_part_as_tune": document["mail"] == shape,
        "scored_count": report.scored_count,
        "history_log_loss": scored,
        "empty_log_loss": report.empty_log_loss,
        "full_log_loss": report.full_log_loss,
        "total_reduction": report.total_reduction,
        "loss_shapley": dict(report.loss_shapley),
        "leave_one_out_worsening": dict(report.leave_one_out_worsening),
        "solo_reduction": dict(report.solo_reduction),
        "mean_abs_contribution": dict(report.mean_abs_contribution),
        "mean_abs_prob_shapley": dict(report.mean_abs_prob_shapley),
        "mean_abs_loss_shapley": dict(report.mean_abs_loss_shapley),
        "contrib_vs_prob_shapley": asdict(report.contrib_vs_prob_shapley),
        "contrib_vs_loss_shapley": asdict(report.contrib_vs_loss_shapley),
    }
    history._write(files.directory / RESULT_FILE, details, replace=True)
    return public


def _public(report: GroupShapleyReport, settings_digest: str) -> dict[str, Any]:
    """Only NFR-010-safe relative shares, relative percentages, and rounded agreement metrics."""
    return {
        "scope": "whole_70_percent_history_period_not_today",
        "settings": settings_digest,
        "value_functions": {
            "primary": "log_loss_reduction",
            "secondary": "target_probability_shift",
        },
        "loss_shapley_share_percent": _percents(report.loss_shapley_shares),
        "mean_abs_contribution_share_percent": _percents(report.mean_abs_contribution_shares),
        "mean_abs_prob_shapley_share_percent": _percents(report.mean_abs_prob_shapley_shares),
        "mean_abs_loss_shapley_share_percent": _percents(report.mean_abs_loss_shapley_shares),
        "leave_one_out_worsening_percent": _percents(report.leave_one_out_worsening),
        "solo_reduction_percent": _percents(report.solo_reduction),
        "group_share_l1_distance": {
            "contrib_vs_loss_shapley": _round2(
                share_l1_distance(report.mean_abs_contribution, report.loss_shapley)
            ),
            "contrib_vs_prob_shapley": _round2(
                share_l1_distance(report.mean_abs_contribution, report.mean_abs_prob_shapley)
            ),
        },
        "per_message_agreement": {
            "contrib_vs_prob_shapley": _agreement_public(report.contrib_vs_prob_shapley),
            "contrib_vs_loss_shapley": _agreement_public(report.contrib_vs_loss_shapley),
        },
    }


def _percents(values: Mapping[str, float]) -> dict[str, float | None]:
    return {g: (round(100.0 * v, 1) if math.isfinite(v) else None) for g, v in values.items()}


def _round2(value: float) -> float | None:
    return round(value, 2) if math.isfinite(value) else None


def _agreement_public(summary: AgreementSummary) -> dict[str, float | None]:
    """Count-free agreement summary (``compared`` stays in the 0600 local file only)."""
    return {
        "mean_spearman": _round2(summary.mean_spearman),
        "top_group_rate": _round2(summary.top_group_rate),
        "mean_share_l1": _round2(summary.mean_share_l1),
        "mean_sign_agreement": _round2(summary.mean_sign_agreement),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("usage: python -m ypka.email.attribution", file=sys.stderr)
        return 2
    files = history.Files(default_dir().parent / "email")
    try:
        found = run(files, index.default_path())
    except history.Refused as exc:
        print(f"ypka: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # type only: never quote mail or tracebacks (NFR-005)
        print(f"ypka: the run failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(history._finite(found), indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
