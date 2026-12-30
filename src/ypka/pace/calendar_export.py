"""Standalone calendar-to-``busy.json`` exporter (FR-002, FR-016, FR-019, D14).

Runs as its own command/process (``python -m ypka.pace.calendar_export``), separate from
pace's loop so the loop never touches any calendar source or holds calendar permission.

Writes ONLY ``{"written_at": <epoch>, "spans": [[start, end], ...]}`` to ``busy.json``
(mode 0600, atomic replace, O_NOFOLLOW). Never writes titles, calendar names, locations,
attendee counts, ids, notes, or URLs to disk, logs, or error messages.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ypka.pace.calendar_busy import (
    BUSY_FILE,
    MAX_BUSY_AGE_SECONDS,
    MAX_BUSY_FUTURE_SECONDS,
)
from ypka.pace.config import default_dir, has_marker, load_config
from ypka.pace.store import DB_NAME, Busy, locked
from ypka.pace.types import BusySpan

MAX_SOURCE_BYTES = 5 * 1024 * 1024
CLIP_PAST_SECONDS = 3600.0
CLIP_FUTURE_SECONDS = 24 * 3600.0
MAX_TIMED_DURATION_SECONDS = 24 * 3600.0
_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$"
)


@dataclass(frozen=True, slots=True)
class SourceResult:
    """Validated timestamp and busy-only spans returned by a source adapter."""

    generated_at: float
    spans: tuple[BusySpan, ...]


class SourceAdapter(Protocol):
    """Pluggable read-only source of busy spans (JSON file now; e.g. gog freebusy later)."""

    def read(
        self,
        now: float,
        *,
        excluded_calendars: Collection[str] = (),
    ) -> SourceResult | None: ...


class JsonFileSource:
    """Reads a pre-exported JSON file and yields ``BusySpan`` pairs only (never details)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(
        self,
        now: float,
        *,
        excluded_calendars: Collection[str] = (),
    ) -> SourceResult | None:
        raw = _read_regular_file(self._path, max_bytes=MAX_SOURCE_BYTES)
        if raw is None:
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
            return _parse_source_json(payload, now=now, excluded_calendars=excluded_calendars)
        except (UnicodeDecodeError, ValueError, OverflowError, RecursionError):
            return None


def export_busy(
    directory: Path,
    *,
    source: SourceAdapter | None = None,
    now: float | None = None,
) -> bool:
    """Export fresh busy-only spans into ``directory / 'busy.json'``.

    Returns ``True`` if ``busy.json`` was written, ``False`` if skipped (pace is ``off``, no
    source configured, or source data is missing/stale/malformed so any old ``busy.json`` ages
    out). Refuses directories without pace's ``.ypka-pace`` marker.
    """
    ref_now = time.time() if now is None else now
    if not math.isfinite(ref_now):
        raise ValueError("now must be a finite timestamp")
    if directory.is_symlink():
        raise ValueError("pace directory must not be a symlink")
    if not directory.is_dir() or not has_marker(directory):
        raise ValueError("refusing to export without .ypka-pace marker")

    config = load_config(directory)
    off_state = _is_pace_off(directory)
    if off_state is None or off_state:
        return False

    adapter = source
    if adapter is None:
        if config.calendar_source_path is None:
            return False
        try:
            source_path = Path(config.calendar_source_path).expanduser()
        except RuntimeError:
            return False
        adapter = JsonFileSource(source_path)

    result = adapter.read(ref_now, excluded_calendars=config.excluded_calendars)
    if result is None:
        return False
    if not _is_fresh(result.generated_at, now=ref_now):
        return False

    cleaned = _select_and_merge(result.spans, now=ref_now)
    written_at = min(ref_now, result.generated_at)
    body = json.dumps(
        {
            "written_at": written_at,
            "spans": [[s.start, s.end] for s in cleaned],
        },
        separators=(",", ":"),
    ).encode("utf-8")

    # Re-verify pace is still marked and not off under the store lock so off/forget always wins.
    with locked(directory):
        if not has_marker(directory):
            return False
        off_now = _is_pace_off(directory)
        if off_now is None or off_now:
            return False
        _write_busy_atomic(directory / BUSY_FILE, body)
    return True


def main(argv: Sequence[str] | None = None, *, now: float | None = None) -> int:
    """Standalone CLI entry point (``python -m ypka.pace.calendar_export``)."""
    parser = argparse.ArgumentParser(
        prog="ypka-pace-export-calendar",
        description="Export busy/free spans only into pace's busy.json (mode 0600)",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="pace state directory (defaults to owner-only local application support folder)",
    )
    args = parser.parse_args(argv)
    directory = args.dir if args.dir is not None else default_dir()
    try:
        exported = export_busy(directory, now=now)
        if not exported:
            print("pace calendar export skipped: no fresh source", file=sys.stderr)
        return 0
    except ValueError:
        print("pace calendar export failed: invalid configuration or folder", file=sys.stderr)
        return 2
    except Busy:
        print("pace calendar export skipped: store busy", file=sys.stderr)
        return 1
    except OSError:
        print("pace calendar export failed: storage error", file=sys.stderr)
        return 1


def _read_regular_file(path: Path, *, max_bytes: int) -> bytes | None:
    """Open the user-configured source read-only (symlinks allowed; regular file <= max_bytes)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65_536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _parse_rfc3339(value: object) -> float | None:
    if not isinstance(value, str) or not _RFC3339_RE.match(value):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    ts = dt.timestamp()
    return ts if math.isfinite(ts) else None


def _is_fresh(generated_at: float, *, now: float) -> bool:
    if not math.isfinite(generated_at):
        return False
    if generated_at > now + MAX_BUSY_FUTURE_SECONDS:
        return False
    return (now - generated_at) <= MAX_BUSY_AGE_SECONDS


def _parse_source_json(
    payload: object,
    *,
    now: float,
    excluded_calendars: Collection[str],
) -> SourceResult | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("ok") is not True:
        return None
    generated_at = _parse_rfc3339(payload.get("generated_at"))
    if generated_at is None or not _is_fresh(generated_at, now=now):
        return None
    raw_events = payload.get("events")
    if not isinstance(raw_events, list):
        return None

    excluded = {
        unicodedata.normalize("NFC", name.strip()).casefold()
        for name in excluded_calendars
        if name.strip()
    }
    spans: list[BusySpan] = []
    for entry in raw_events:
        if not isinstance(entry, dict):
            return None
        is_all_day = entry.get("is_all_day")
        if type(is_all_day) is not bool:
            return None
        cal_name = entry.get("calendar")
        if not isinstance(cal_name, str):
            return None
        start = _parse_rfc3339(entry.get("start_date"))
        end = _parse_rfc3339(entry.get("end_date"))
        if start is None or end is None:
            return None
        if is_all_day:
            continue
        if unicodedata.normalize("NFC", cal_name.strip()).casefold() in excluded:
            continue
        if end <= start:
            continue
        if (end - start) >= MAX_TIMED_DURATION_SECONDS:
            continue
        spans.append(BusySpan(start, end))

    # Return unmerged single-entry spans; export_busy selects and merges once so a merged pair of
    # long meetings is never mistakenly dropped by the per-entry 24-hour filter.
    return SourceResult(generated_at=generated_at, spans=tuple(spans))


def _select_and_merge(spans: Sequence[BusySpan], *, now: float) -> tuple[BusySpan, ...]:
    """Keep every valid span overlapping ``[now - 1h, now + 24h]`` whole, then merge overlaps."""
    lo = now - CLIP_PAST_SECONDS
    hi = now + CLIP_FUTURE_SECONDS
    selected: list[BusySpan] = []
    for sp in spans:
        if sp.end <= sp.start or (sp.end - sp.start) >= MAX_TIMED_DURATION_SECONDS:
            continue
        if sp.end <= lo or sp.start >= hi:
            continue
        selected.append(sp)
    if not selected:
        return ()
    selected.sort(key=lambda sp: (sp.start, sp.end))
    merged: list[BusySpan] = [selected[0]]
    for sp in selected[1:]:
        last = merged[-1]
        if sp.start <= last.end:
            merged[-1] = BusySpan(last.start, max(last.end, sp.end))
        else:
            merged.append(sp)
    return tuple(merged)


def _is_pace_off(directory: Path) -> bool | None:
    """Return ``True`` if pace is off, ``False`` if on or no store yet, ``None`` if unreadable."""
    db_path = directory / DB_NAME
    if db_path.is_symlink():
        return None
    if not db_path.exists():
        return False
    if not db_path.is_file():
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        db = sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        return None
    try:
        row = db.execute("SELECT off FROM current_state WHERE id = 1").fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return bool(row[0]) if row is not None else False


def _write_busy_atomic(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise ValueError("busy file must not be a symlink")
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_symlink():
            raise ValueError("busy file must not be a symlink")
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
