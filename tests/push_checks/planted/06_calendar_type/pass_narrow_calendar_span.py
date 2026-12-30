"""Harmless look-alike: narrow (start, end) calendar span with pure helper methods."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BusySpan:
    start: float
    end: float

    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def contains(self, ts: float) -> bool:
        return self.start <= ts < self.end
