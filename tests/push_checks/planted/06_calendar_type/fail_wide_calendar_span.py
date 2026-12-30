"""Planted failure: calendar span type carries extra fields beyond (start, end)."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BusySpan:
    start: float
    end: float
    title: str = ""
