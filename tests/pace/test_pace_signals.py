"""Reading idle time, the lock and sleep (FR-001, FR-018)."""

from __future__ import annotations

import math
import sys

import pytest

from ypka.pace.signals import SignalUnavailable, SleepMeter, idle_seconds, is_locked

on_a_mac = pytest.mark.skipif(sys.platform != "darwin", reason="asks macOS")


@pytest.mark.parametrize("answer", [-1.0, math.nan, math.inf])
def test_an_impossible_idle_time_is_unavailable(answer: float) -> None:
    with pytest.raises(SignalUnavailable):
        idle_seconds(lambda: answer)


@pytest.mark.parametrize(
    ("locked", "on_screen", "expected"),
    [
        (None, True, False),  # macOS leaves the lock out while the screen is open
        (False, True, False),
        (True, True, True),
        (None, False, True),  # somebody else's session is on the screen
    ],
)
def test_locked_or_another_session(
    locked: bool | None, on_screen: bool | None, expected: bool
) -> None:
    assert is_locked(lambda: (locked, on_screen)) is expected


def test_a_lock_that_macos_no_longer_reports_is_unavailable() -> None:
    with pytest.raises(SignalUnavailable):
        is_locked(lambda: (None, None))


def test_sleep_is_the_growth_between_two_looks() -> None:
    answers = iter([100.0, 100.0, 460.0, 459.9, 460.0])
    meter = SleepMeter(lambda: next(answers))
    looks = [meter.slept_since_last_look() for _ in range(4)]
    assert looks == [0.0, 360.0, 0.0, 0.0]  # what came before the meter is not counted


@on_a_mac
def test_macos_answers() -> None:
    try:
        assert idle_seconds() >= 0.0
        assert is_locked() in (True, False)
    except SignalUnavailable:
        pytest.skip("no login session here")
    assert SleepMeter().slept_since_last_look() < 1.0
