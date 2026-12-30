"""Publishable H1 summary formatter (SPEC 'What may be published', D9).

Only four fields exist on ``PublicH1Summary``: outcome verdict, percentage-point lift with its
95% confidence interval, and whether NFR-004 stopped the module. There is no place for counts,
hours, dates, times of day, or per-day numbers.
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
    lift_points: float
    ci_low_points: float
    ci_high_points: float
    stopped_by_nfr004: bool

    def __post_init__(self) -> None:
        if self.outcome not in ("shown", "refuted", "not shown"):
            raise ValueError("outcome must be 'shown', 'refuted', or 'not shown'")
        for val in (self.lift_points, self.ci_low_points, self.ci_high_points):
            if not math.isfinite(val):
                raise ValueError("public summary numbers must be finite")
        if self.ci_low_points > self.ci_high_points:
            raise ValueError("ci_low_points cannot exceed ci_high_points")


def format_public_h1(summary: PublicH1Summary) -> str:
    """Render a publishable markdown summary containing only SPEC-allowed fields (D9)."""
    annoyance = "stopped the module" if summary.stopped_by_nfr004 else "did not stop the module"
    return "\n".join(
        [
            f"- **H1 (NFR-002):** {summary.outcome}.",
            (
                f"- **Difference:** {summary.lift_points:+.1f} percentage points"
                f" (95% CI: {summary.ci_low_points:+.1f} to {summary.ci_high_points:+.1f},"
                " resampling whole days)."
            ),
            f"- **Annoyance stop (NFR-004):** {annoyance}.",
        ]
    )
