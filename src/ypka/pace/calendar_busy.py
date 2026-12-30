"""Read-only ``busy.json`` reader for pace's loop (FR-002, FR-003, FR-016).

This module reads ONLY ``busy.json`` inside pace's own state directory. It never imports the
exporter or opens any calendar source file. Any missing, symlinked, stale (> 15 minutes),
future (> 1 minute), oversized, or schema-invalid file yields ``None`` so pace falls back to
input alone.
"""

from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path

from ypka.pace.types import BusySpan

BUSY_FILE = "busy.json"
MAX_BUSY_AGE_SECONDS = 15 * 60.0
MAX_BUSY_FUTURE_SECONDS = 60.0
MAX_BUSY_BYTES = 1_048_576
_ALLOWED_KEYS = frozenset({"written_at", "spans"})


def _read_busy_raw(directory: Path) -> bytes | None:
    if directory.is_symlink():
        return None
    path = directory / BUSY_FILE
    if path.is_symlink():
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65_536, MAX_BUSY_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BUSY_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_busy_written_at(directory: Path) -> float | None:
    """Return finite ``written_at`` from ``busy.json`` regardless of age, or ``None``."""
    raw = _read_busy_raw(directory)
    if raw is None:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        written_at = payload.get("written_at")
        if type(written_at) not in (int, float) or not math.isfinite(written_at):
            return None
        return float(written_at)
    except (UnicodeDecodeError, ValueError, OverflowError, RecursionError):
        return None


def read_busy_json(directory: Path, *, now: float) -> tuple[BusySpan, ...] | None:
    """Read validated busy spans from ``directory / 'busy.json'``, or ``None`` if unavailable."""
    if not math.isfinite(now):
        return None
    raw = _read_busy_raw(directory)
    if raw is None:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
        return _parse_busy_payload(payload, now=now)
    except (UnicodeDecodeError, ValueError, OverflowError, RecursionError):
        return None


def _parse_busy_payload(payload: object, *, now: float) -> tuple[BusySpan, ...] | None:
    if not isinstance(payload, dict) or set(payload) != _ALLOWED_KEYS:
        return None
    written_at = payload["written_at"]
    if type(written_at) not in (int, float) or not math.isfinite(written_at):
        return None
    written = float(written_at)
    if written > now + MAX_BUSY_FUTURE_SECONDS or (now - written) > MAX_BUSY_AGE_SECONDS:
        return None

    raw_spans = payload["spans"]
    if not isinstance(raw_spans, list):
        return None
    spans: list[BusySpan] = []
    for item in raw_spans:
        if not isinstance(item, list) or len(item) != 2:
            return None
        start, end = item
        if type(start) not in (int, float) or type(end) not in (int, float):
            return None
        start_f = float(start)
        end_f = float(end)
        if not math.isfinite(start_f) or not math.isfinite(end_f) or end_f < start_f:
            return None
        spans.append(BusySpan(start_f, end_f))
    return tuple(spans)
