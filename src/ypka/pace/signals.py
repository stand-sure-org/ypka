"""What pace reads from macOS: seconds without input, locked or not, and time asleep (FR-001).

No keys, no apps, no windows: the two C libraries below are asked only for a number and for two
yes-or-no values. Nothing here needs a permission from the person.
"""

from __future__ import annotations

import ctypes
import math
import time
from collections.abc import Callable
from functools import cache

_CORE_GRAPHICS = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_HARDWARE = 1  # kCGEventSourceStateHIDSystemState
_ANY_INPUT = 0xFFFFFFFF  # kCGAnyInputEventType
_UTF8 = 0x08000100


class SignalUnavailable(RuntimeError):
    """macOS did not answer, so this minute is unknown (FR-018)."""


@cache
def _libraries() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    try:
        graphics, foundation = ctypes.CDLL(_CORE_GRAPHICS), ctypes.CDLL(_CORE_FOUNDATION)
    except OSError as error:
        raise SignalUnavailable("macOS libraries not found") from error
    pointer = ctypes.c_void_p
    graphics.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
    graphics.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    graphics.CGSessionCopyCurrentDictionary.restype = pointer
    graphics.CGSessionCopyCurrentDictionary.argtypes = []
    foundation.CFStringCreateWithCString.restype = pointer
    foundation.CFStringCreateWithCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_uint32]
    foundation.CFDictionaryGetValue.restype = pointer
    foundation.CFDictionaryGetValue.argtypes = [pointer, pointer]
    foundation.CFGetTypeID.restype = ctypes.c_ulong
    foundation.CFGetTypeID.argtypes = [pointer]
    foundation.CFBooleanGetTypeID.restype = ctypes.c_ulong
    foundation.CFBooleanGetTypeID.argtypes = []
    foundation.CFBooleanGetValue.restype = ctypes.c_ubyte
    foundation.CFBooleanGetValue.argtypes = [pointer]
    foundation.CFRelease.restype = None
    foundation.CFRelease.argtypes = [pointer]
    return graphics, foundation


def _ask_idle() -> float:
    graphics, _ = _libraries()
    return float(graphics.CGEventSourceSecondsSinceLastEventType(_HARDWARE, _ANY_INPUT))


def _ask_session() -> tuple[bool | None, bool | None]:
    """``(locked, on screen)``; ``None`` where macOS leaves the value out."""
    graphics, foundation = _libraries()
    session = graphics.CGSessionCopyCurrentDictionary()
    if not session:
        raise SignalUnavailable("no login session")

    def flag(name: bytes) -> bool | None:
        key = foundation.CFStringCreateWithCString(None, name, _UTF8)
        if not key:  # releasing nothing would end the process
            raise SignalUnavailable("no memory for a name")
        try:
            value = foundation.CFDictionaryGetValue(session, key)
            if not value or foundation.CFGetTypeID(value) != foundation.CFBooleanGetTypeID():
                return None
            return bool(foundation.CFBooleanGetValue(value))
        finally:
            foundation.CFRelease(key)

    try:
        return flag(b"CGSSessionScreenIsLocked"), flag(b"kCGSSessionOnConsoleKey")
    finally:
        foundation.CFRelease(session)


def idle_seconds(ask: Callable[[], float] = _ask_idle) -> float:
    """Seconds since the keyboard, mouse or trackpad was last used."""
    seconds = ask()
    if not math.isfinite(seconds) or seconds < 0.0:
        raise SignalUnavailable("no usable idle time")
    return seconds


def is_locked(ask: Callable[[], tuple[bool | None, bool | None]] = _ask_session) -> bool:
    """Whether the screen is locked, or shows somebody else's session."""
    locked, on_screen = ask()
    if locked is None and on_screen is None:
        raise SignalUnavailable("macOS no longer says whether the screen is locked")
    return locked is True or on_screen is False


def _asleep_since_boot() -> float:
    """One clock runs on while the Mac sleeps and the other stops: the difference is sleep."""
    try:
        return time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - time.clock_gettime(
            time.CLOCK_UPTIME_RAW
        )
    except (AttributeError, OSError) as error:
        raise SignalUnavailable("no macOS clocks") from error


class SleepMeter:
    """Seconds asleep between two looks, measured and never guessed from a gap (FR-018).

    It knows nothing about the time before it was made: that gap stays unknown.
    """

    def __init__(self, ask: Callable[[], float] = _asleep_since_boot) -> None:
        self._ask = ask
        self._last = ask()

    def slept_since_last_look(self) -> float:
        now = self._ask()
        slept = max(0.0, now - self._last)
        self._last = max(self._last, now)  # the clocks are read one after the other: jitter
        return slept
