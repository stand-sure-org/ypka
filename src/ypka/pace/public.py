"""Publishable H1 summary formatter (SPEC 'What may be published', D9).

Only five fields exist on ``PublicH1Summary``: outcome verdict, percentage-point lift with its
95% confidence interval (``None`` when H1 closes at 12 weeks without enough data to estimate),
and whether NFR-004 stopped the module. There is no place for counts, hours, dates, times of
day, or per-day numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

H1Outcome = Literal["shown", "refuted", "not shown"]


@dataclass(frozen=True, slots=True)
class PublicH1Summary:
    """The only real-use summary pace is allowed to write for publication (D9)."""

    outcome: H1Outcome
    lift_points: float | None
    ci_low_points: float | None
    ci_high_points: float | None
    stopped_by_nfr004: bool

    def __post_init__(self) -> None:
        if self.outcome not in ("shown", "refuted", "not shown"):
            raise ValueError("outcome must be 'shown', 'refuted', or 'not shown'")
        if self.lift_points is None and self.ci_low_points is None and self.ci_high_points is None:
            if self.outcome != "not shown":
                raise ValueError("outcome must be 'not shown' when lift/CI is unavailable")
            return
        if self.lift_points is None or self.ci_low_points is None or self.ci_high_points is None:
            raise ValueError("lift_points, ci_low_points, and ci_high_points must all be set")
        for val in (self.lift_points, self.ci_low_points, self.ci_high_points):
            if not math.isfinite(val):
                raise ValueError("public summary numbers must be finite")
        if self.ci_low_points > self.ci_high_points:
            raise ValueError("ci_low_points cannot exceed ci_high_points")


def format_public_h1(summary: PublicH1Summary) -> str:
    """Render a publishable markdown summary containing only SPEC-allowed fields (D9)."""
    annoyance = "stopped the module" if summary.stopped_by_nfr004 else "did not stop the module"
    if (
        summary.lift_points is None
        or summary.ci_low_points is None
        or summary.ci_high_points is None
    ):
        diff_line = "- **Difference:** not enough data to estimate."
    else:
        diff_line = (
            f"- **Difference:** {summary.lift_points:+.1f} percentage points"
            f" (95% CI: {summary.ci_low_points:+.1f} to {summary.ci_high_points:+.1f},"
            " resampling whole days)."
        )
    return "\n".join(
        [
            f"- **H1 (NFR-002):** {summary.outcome}.",
            diff_line,
            f"- **Annoyance stop (NFR-004):** {annoyance}.",
        ]
    )
