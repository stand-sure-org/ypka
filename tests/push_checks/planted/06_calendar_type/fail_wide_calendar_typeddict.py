"""Planted failure: TypedDict calendar span carries location/calendar_name."""

from typing import TypedDict


class BusySpan(TypedDict):
    start: float
    end: float
    location: str
