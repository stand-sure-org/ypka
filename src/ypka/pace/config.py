"""Owner-only settings and directory-ownership checks for pace (FR-002, FR-011, FR-016).

Excluded calendar names live only in ``settings.toml`` (mode 0600 inside a 0700 directory)
and are never written to the store, logs, status output, or error messages.

A pace state directory carries a marker file (``.ypka-pace``). Read commands never create
files or change permissions; write commands refuse any non-empty directory that is not owned
by pace.
"""

from __future__ import annotations

import math
import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ypka.pace.types import Settings

SETTINGS_FILE = "settings.toml"
MARKER_FILE = ".ypka-pace"
LOCK_FILE = "lock"
MARKER_BYTES = b"ypka-pace\n"
DEFAULT_RETENTION_DAYS = 14
MIN_RETENTION_DAYS = 7
"""NFR-004 counts pauses over 7 days, so nothing may expire before that."""
H1_HORIZON_DAYS = 12 * 7
H1_HORIZON_SECONDS = H1_HORIZON_DAYS * 86_400.0


@dataclass(frozen=True, slots=True)
class PaceConfig:
    """All configurable pace settings (FR-002, FR-011, FR-016)."""

    settings: Settings = field(default_factory=Settings)
    excluded_calendars: tuple[str, ...] = ()
    calendar_source_path: str | None = None
    retention_days: int = DEFAULT_RETENTION_DAYS
    h1_active: bool = False
    h1_started_at: float | None = None
    h1_scored_at: float | None = None

    def __post_init__(self) -> None:
        if self.retention_days < MIN_RETENTION_DAYS:
            raise ValueError(f"retention_days must be at least {MIN_RETENTION_DAYS}")
        if self.calendar_source_path is not None and (
            not isinstance(self.calendar_source_path, str) or not self.calendar_source_path.strip()
        ):
            raise ValueError("calendar_source_path must be a non-empty string")
        if self.h1_started_at is not None and not math.isfinite(self.h1_started_at):
            raise ValueError("h1_started_at must be finite")
        if self.h1_scored_at is not None and not math.isfinite(self.h1_scored_at):
            raise ValueError("h1_scored_at must be finite")
        if (
            self.h1_started_at is not None
            and self.h1_scored_at is not None
            and self.h1_scored_at < self.h1_started_at
        ):
            raise ValueError("h1_scored_at cannot precede h1_started_at")
        if any(not isinstance(c, str) or not c.strip() for c in self.excluded_calendars):
            raise ValueError("excluded_calendars entries must be non-empty strings")


def default_dir() -> Path:
    """Unsynced local directory for pace state, logs, and settings (FR-016)."""
    override = os.environ.get("YPKA_PACE_DIR")
    if override:
        return Path(override).expanduser()
    return _builtin_default_dir()


def _builtin_default_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "ypka" / "pace"


def has_marker(directory: Path) -> bool:
    """True if ``directory`` carries pace's marker file (not a symlink; empty still counts)."""
    marker = directory / MARKER_FILE
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        return marker.read_bytes() in (b"", MARKER_BYTES)
    except OSError:
        return False


def _is_default_location(directory: Path) -> bool:
    try:
        return directory.resolve() == _builtin_default_dir().resolve()
    except OSError:
        return False


def _existing_dir_is_pace_owned(directory: Path) -> bool:
    """Whether an existing directory may be used by pace without harming unrelated files.

    Accepted:
    - Has pace's ``.ypka-pace`` marker.
    - Empty directory.
    - The built-in default location containing only a hand-written ``settings.toml``.
    """
    if has_marker(directory):
        return True
    entries = {p.name for p in directory.iterdir()}
    if not entries:
        return True
    return entries == {SETTINGS_FILE} and _is_default_location(directory)


def assert_readable_dir(directory: Path) -> None:
    """Verify ``directory`` is safe for read-only commands without touching modes or files."""
    if directory.is_symlink():
        raise ValueError("pace directory must not be a symlink")
    if not directory.exists():
        return
    if not directory.is_dir():
        raise ValueError("pace path is not a directory")
    if not _existing_dir_is_pace_owned(directory):
        raise ValueError("directory is not a pace folder (missing .ypka-pace marker)")


def ensure_pace_dir(directory: Path) -> None:
    """Ensure ``directory`` is an owner-only (0700) pace folder with its marker file (FR-016)."""
    if directory.is_symlink():
        raise ValueError("pace directory must not be a symlink")
    if directory.exists():
        if not directory.is_dir():
            raise ValueError("pace path is not a directory")
        if not _existing_dir_is_pace_owned(directory):
            raise ValueError("refusing to modify directory without .ypka-pace marker")
    else:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("pace directory must not be a symlink")
    if stat.S_IMODE(directory.stat().st_mode) != 0o700:
        directory.chmod(0o700)
    write_marker(directory)
    settings_path = directory / SETTINGS_FILE
    if (
        settings_path.is_file()
        and not settings_path.is_symlink()
        and stat.S_IMODE(settings_path.stat().st_mode) != 0o600
    ):
        settings_path.chmod(0o600)


def write_marker(directory: Path) -> None:
    """Atomically write pace's ``.ypka-pace`` marker file (0600) if not already present."""
    marker = directory / MARKER_FILE
    if marker.is_symlink():
        raise ValueError("pace marker must not be a symlink")
    if has_marker(directory):
        return
    tmp = directory / f".{MARKER_FILE}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, MARKER_BYTES)
        os.fsync(fd)
    except Exception:
        os.close(fd)
        if tmp.exists():
            tmp.unlink()
        raise
    os.close(fd)
    if marker.is_symlink():
        tmp.unlink()
        raise ValueError("pace marker must not be a symlink")
    os.replace(tmp, marker)
    os.chmod(marker, 0o600)


def write_private_text(path: Path, text: str) -> None:
    """Write ``text`` atomically into an owner-only (0600, O_NOFOLLOW) file in a pace folder."""
    ensure_pace_dir(path.parent)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    except Exception:
        os.close(fd)
        if tmp.exists():
            tmp.unlink()
        raise
    os.close(fd)
    if path.is_symlink():
        tmp.unlink()
        raise ValueError("refusing to overwrite symlink")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def load_config(directory: Path) -> PaceConfig:
    """Read ``settings.toml`` if present without modifying any file or mode.

    Refuses non-pace directories. Error messages name only the invalid setting key, never any
    calendar name or raw file text (FR-002).
    """
    assert_readable_dir(directory)
    path = directory / SETTINGS_FILE
    if path.is_symlink():
        raise ValueError("settings file must not be a symlink")
    if not path.exists():
        return PaceConfig()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        raw = os.read(fd, 1_048_576)
    finally:
        os.close(fd)
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise ValueError("settings.toml is not valid TOML") from None
    return _parse_config(data)


def save_config(directory: Path, config: PaceConfig) -> Path:
    """Persist ``config`` to ``settings.toml`` with 0600 permissions inside a pace folder."""
    path = directory / SETTINGS_FILE
    write_private_text(path, _format_toml(config))
    return path


def _parse_config(data: dict[str, Any]) -> PaceConfig:
    allowed_top = {
        "break_minutes",
        "first_nudge_minutes",
        "firm_nudge_minutes",
        "after_busy_minutes",
        "before_busy_minutes",
        "max_first_per_day",
        "max_firm_per_day",
        "quiet_hours",
        "hold_back_pairs",
        "outcome_window_minutes",
        "max_gap_minutes",
        "excluded_calendars",
        "calendar_source_path",
        "retention_days",
        "h1_active",
        "h1_started_at",
        "h1_scored_at",
    }
    unknown = set(data) - allowed_top
    if unknown:
        raise ValueError("settings.toml contains an unknown setting key")

    defaults = Settings()
    quiet_raw = data.get("quiet_hours", defaults.quiet_hours)
    quiet_hours: tuple[int, int] | None
    if quiet_raw is None or quiet_raw == []:
        quiet_hours = None
    elif (
        isinstance(quiet_raw, (list, tuple))
        and len(quiet_raw) == 2
        and all(type(v) is int for v in quiet_raw)
    ):
        quiet_hours = (quiet_raw[0], quiet_raw[1])
    else:
        raise ValueError("quiet_hours must be two integers [start_hour, end_hour] or empty")

    settings = Settings(
        break_minutes=_req_int(data, "break_minutes", defaults.break_minutes),
        first_nudge_minutes=_req_int(data, "first_nudge_minutes", defaults.first_nudge_minutes),
        firm_nudge_minutes=_req_int(data, "firm_nudge_minutes", defaults.firm_nudge_minutes),
        after_busy_minutes=_req_int(data, "after_busy_minutes", defaults.after_busy_minutes),
        before_busy_minutes=_req_int(data, "before_busy_minutes", defaults.before_busy_minutes),
        max_first_per_day=_req_int(data, "max_first_per_day", defaults.max_first_per_day),
        max_firm_per_day=_req_int(data, "max_firm_per_day", defaults.max_firm_per_day),
        quiet_hours=quiet_hours,
        hold_back_pairs=_req_bool(data, "hold_back_pairs", defaults.hold_back_pairs),
        outcome_window_minutes=_req_int(
            data, "outcome_window_minutes", defaults.outcome_window_minutes
        ),
        max_gap_minutes=_req_int(data, "max_gap_minutes", defaults.max_gap_minutes),
    )

    excl_raw = data.get("excluded_calendars", [])
    if not isinstance(excl_raw, list) or not all(isinstance(x, str) for x in excl_raw):
        raise ValueError("excluded_calendars must be a list of strings")

    source_raw = data.get("calendar_source_path")
    if source_raw is None:
        calendar_source_path = None
    elif isinstance(source_raw, str):
        calendar_source_path = source_raw
    else:
        raise ValueError("calendar_source_path must be a string")

    started_raw = data.get("h1_started_at")
    if started_raw is None:
        h1_started_at = None
    elif type(started_raw) in (int, float):
        h1_started_at = float(started_raw)
    else:
        raise ValueError("h1_started_at must be a number")

    scored_raw = data.get("h1_scored_at")
    if scored_raw is None:
        h1_scored_at = None
    elif type(scored_raw) in (int, float):
        h1_scored_at = float(scored_raw)
    else:
        raise ValueError("h1_scored_at must be a number")

    return PaceConfig(
        settings=settings,
        excluded_calendars=tuple(excl_raw),
        calendar_source_path=calendar_source_path,
        retention_days=_req_int(data, "retention_days", DEFAULT_RETENTION_DAYS),
        h1_active=_req_bool(data, "h1_active", False),
        h1_started_at=h1_started_at,
        h1_scored_at=h1_scored_at,
    )


def _req_int(data: dict[str, Any], key: str, default: int) -> int:
    if key not in data:
        return default
    val = data[key]
    if type(val) is not int:
        raise ValueError(f"{key} must be an integer")
    return val


def _req_bool(data: dict[str, Any], key: str, default: bool) -> bool:
    if key not in data:
        return default
    val = data[key]
    if type(val) is not bool:
        raise ValueError(f"{key} must be a boolean")
    return val


def _toml_str(value: str) -> str:
    """Encode ``value`` as a valid TOML basic string, escaping all control characters."""
    escapes = {
        "\\": "\\\\",
        '"': '\\"',
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\f": "\\f",
        "\r": "\\r",
    }
    parts: list[str] = []
    for ch in value:
        if ch in escapes:
            parts.append(escapes[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            parts.append(f"\\u{ord(ch):04x}")
        else:
            parts.append(ch)
    return '"' + "".join(parts) + '"'


def _format_toml(config: PaceConfig) -> str:
    s = config.settings
    lines = [
        "# Pace settings (owner-only 0600, FR-011 / FR-016)",
        f"break_minutes = {s.break_minutes}",
        f"first_nudge_minutes = {s.first_nudge_minutes}",
        f"firm_nudge_minutes = {s.firm_nudge_minutes}",
        f"after_busy_minutes = {s.after_busy_minutes}",
        f"before_busy_minutes = {s.before_busy_minutes}",
        f"max_first_per_day = {s.max_first_per_day}",
        f"max_firm_per_day = {s.max_firm_per_day}",
        f"quiet_hours = [{s.quiet_hours[0]}, {s.quiet_hours[1]}]"
        if s.quiet_hours is not None
        else "quiet_hours = []",
        f"hold_back_pairs = {'true' if s.hold_back_pairs else 'false'}",
        f"outcome_window_minutes = {s.outcome_window_minutes}",
        f"max_gap_minutes = {s.max_gap_minutes}",
        f"retention_days = {config.retention_days}",
        f"h1_active = {'true' if config.h1_active else 'false'}",
    ]
    if config.h1_started_at is not None:
        lines.append(f"h1_started_at = {config.h1_started_at}")
    if config.h1_scored_at is not None:
        lines.append(f"h1_scored_at = {config.h1_scored_at}")
    if config.calendar_source_path is not None:
        lines.append(f"calendar_source_path = {_toml_str(config.calendar_source_path)}")
    if config.excluded_calendars:
        quoted = ", ".join(_toml_str(c) for c in config.excluded_calendars)
        lines.append(f"excluded_calendars = [{quoted}]")
    else:
        lines.append("excluded_calendars = []")
    return "\n".join(lines) + "\n"
