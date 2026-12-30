"""Tests for standalone calendar exporter and busy.json reader (FR-002, FR-003, FR-016, D14).

All fixtures are invented; zero real calendar files or external calendar tools are touched.
"""

from __future__ import annotations

import builtins
import json
import os
import stat
from collections.abc import Collection
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ypka.pace import (
    BUSY_FILE,
    BusySpan,
    PaceConfig,
    PaceStore,
    Settings,
    forget,
    load_config,
    read_busy_json,
    save_config,
    status,
)
from ypka.pace import cli as pace_cli
from ypka.pace.calendar_export import (
    MAX_SOURCE_BYTES,
    JsonFileSource,
    SourceResult,
    export_busy,
)
from ypka.pace.calendar_export import main as export_main
from ypka.pace.loop import Loop, MacSignals

EST = timezone(timedelta(hours=-5))
NOW_DT = datetime(2026, 7, 15, 10, 0, 0, tzinfo=EST)
NOW_TS = NOW_DT.timestamp()


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _event(
    start: datetime,
    end: datetime,
    *,
    calendar: str = "Work",
    is_all_day: bool = False,
    title: str = "CANARY_SECRET_TITLE",
    location: str = "CANARY_ROOM_42",
    notes: str = "CANARY_NOTES",
    url: str = "https://canary.example/meet",
) -> dict[str, object]:
    return {
        "id": "CANARY_EVT_ID",
        "title": title,
        "calendar": calendar,
        "location": location,
        "notes": notes,
        "is_all_day": is_all_day,
        "start_date": _iso(start),
        "end_date": _iso(end),
        "attendees": ["CANARY_ATTENDEE_A", "CANARY_ATTENDEE_B"],
        "url": url,
    }


def _write_source(
    path: Path,
    events: list[dict[str, object]],
    *,
    ok: object = True,
    generated_at: object | None = ...,
) -> Path:
    gen = _iso(NOW_DT - timedelta(minutes=2)) if generated_at is ... else generated_at
    payload = {
        "ok": ok,
        "generated_at": gen,
        "count": len(events),
        "events": events,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _init_pace_dir(tmp_path: Path, source_path: Path | None = None, **cfg_kwargs: object) -> Path:
    pace_dir = tmp_path / "pace"
    save_config(
        pace_dir,
        PaceConfig(
            calendar_source_path=str(source_path) if source_path is not None else None,
            **cfg_kwargs,  # type: ignore[arg-type]
        ),
    )
    return pace_dir


def test_export_filters_clips_merges_and_writes_minimal_0600_busy_json(tmp_path: Path) -> None:
    src = _write_source(
        tmp_path / "calendar_source.json",
        [
            # All-day event: dropped.
            _event(
                NOW_DT.replace(hour=0, minute=0),
                NOW_DT.replace(hour=0, minute=0) + timedelta(days=1),
                is_all_day=True,
                title="CANARY_ALL_DAY",
            ),
            # Excluded calendar (trimmed + case-insensitive + NFC/NFD Unicode): dropped.
            _event(
                NOW_DT + timedelta(minutes=10),
                NOW_DT + timedelta(minutes=40),
                calendar="  Cafe\u0301_CAL  ",
                title="CANARY_EXCLUDED",
            ),
            # Timed >= 24h banner: dropped.
            _event(
                NOW_DT,
                NOW_DT + timedelta(hours=24),
                title="CANARY_24H",
            ),
            # Inverted and zero-length: dropped.
            _event(NOW_DT + timedelta(hours=2), NOW_DT + timedelta(hours=1)),
            _event(NOW_DT + timedelta(hours=2), NOW_DT + timedelta(hours=2)),
            # Too far in past (>1h ago) and too far in future (>24h ahead): dropped.
            _event(NOW_DT - timedelta(hours=3), NOW_DT - timedelta(hours=2)),
            _event(NOW_DT + timedelta(hours=26), NOW_DT + timedelta(hours=27)),
            # Starts 2h ago, ends 20m ago -> overlaps [now-1h, now+24h], kept WHOLE (FR-021).
            _event(NOW_DT - timedelta(hours=2), NOW_DT - timedelta(minutes=20)),
            # Overlapping + touching meetings -> merged into one span [now+1h, now+2h30m].
            _event(NOW_DT + timedelta(hours=1), NOW_DT + timedelta(hours=1, minutes=45)),
            _event(NOW_DT + timedelta(hours=1, minutes=30), NOW_DT + timedelta(hours=2)),
            _event(
                NOW_DT + timedelta(hours=2),
                NOW_DT + timedelta(hours=2, minutes=30),
                # Also accept Z format.
            ),
            # Straddles now + 24h boundary -> kept WHOLE [now + 23h30m, now + 25h].
            _event(NOW_DT + timedelta(hours=23, minutes=30), NOW_DT + timedelta(hours=25)),
        ],
        generated_at=(NOW_DT - timedelta(minutes=3)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    pace_dir = _init_pace_dir(tmp_path, src, excluded_calendars=("caf\u00e9_cal",))

    assert export_busy(pace_dir, now=NOW_TS) is True
    busy_path = pace_dir / BUSY_FILE
    assert stat.S_IMODE(busy_path.stat().st_mode) == 0o600

    raw_text = busy_path.read_text(encoding="utf-8")
    assert "CANARY" not in raw_text
    assert "personal_cal" not in raw_text.lower()
    assert "Work" not in raw_text
    assert "canary.example" not in raw_text

    data = json.loads(raw_text)
    assert set(data) == {"written_at", "spans"}
    # End-to-end freshness: written_at = min(now, generated_at) = now - 3 min.
    assert data["written_at"] == pytest.approx(NOW_TS - 180.0)
    assert data["spans"] == [
        [NOW_TS - 7200.0, NOW_TS - 1200.0],
        [NOW_TS + 3600.0, NOW_TS + 9000.0],
        [NOW_TS + 23.5 * 3600.0, NOW_TS + 25 * 3600.0],
    ]

    # Readable via read_busy_json up to 15 min from generated_at (12 min from now), stale after.
    spans = read_busy_json(pace_dir, now=NOW_TS + 12 * 60.0)
    assert spans is not None
    assert len(spans) == 3
    assert read_busy_json(pace_dir, now=NOW_TS + 12 * 60.0 + 1.0) is None


@pytest.mark.parametrize(
    "bad_source",
    [
        {"ok": False, "generated_at": _iso(NOW_DT), "count": 0, "events": []},
        {
            "ok": True,
            "generated_at": _iso(NOW_DT - timedelta(minutes=16)),
            "count": 0,
            "events": [],
        },
        {
            "ok": True,
            "generated_at": _iso(NOW_DT + timedelta(seconds=61)),
            "count": 0,
            "events": [],
        },
        {
            "ok": True,
            "generated_at": "2026-07-15T10:00:00",  # naive (no offset)
            "count": 0,
            "events": [],
        },
        {
            "ok": True,
            "generated_at": _iso(NOW_DT),
            "count": 1,
            "events": [
                {
                    "is_all_day": False,
                    "calendar": "Work",
                    "start_date": "2026-07-15T11:00:00",  # naive date -> fail whole export
                    "end_date": _iso(NOW_DT + timedelta(hours=2)),
                }
            ],
        },
        {
            "ok": True,
            "generated_at": _iso(NOW_DT),
            "count": 1,
            "events": [
                {
                    "is_all_day": "false",  # non-bool -> fail whole export
                    "calendar": "Work",
                    "start_date": _iso(NOW_DT + timedelta(hours=1)),
                    "end_date": _iso(NOW_DT + timedelta(hours=2)),
                }
            ],
        },
        {
            "ok": True,
            "generated_at": _iso(NOW_DT),
            "count": 1,
            "events": [
                {
                    "is_all_day": False,
                    "calendar": None,  # missing calendar string -> fail whole export
                    "start_date": _iso(NOW_DT + timedelta(hours=1)),
                    "end_date": _iso(NOW_DT + timedelta(hours=2)),
                }
            ],
        },
        {
            "ok": True,
            "generated_at": _iso(NOW_DT),
            "count": 1,
            "events": [
                {
                    "is_all_day": True,
                    "calendar": "Work",
                    "start_date": "2026-07-15",  # date-only without seconds+offset -> refused
                    "end_date": "2026-07-16",
                }
            ],
        },
    ],
)
def test_bad_or_stale_source_skips_whole_export_so_old_busy_ages_out(
    tmp_path: Path, bad_source: dict[str, object]
) -> None:
    src = tmp_path / "src.json"
    src.write_text(json.dumps(bad_source), encoding="utf-8")
    pace_dir = _init_pace_dir(tmp_path, src)
    # Pre-existing busy.json stays untouched (so it ages out naturally).
    existing = json.dumps({"written_at": NOW_TS - 600.0, "spans": []})
    (pace_dir / BUSY_FILE).write_text(existing, encoding="utf-8")

    assert export_busy(pace_dir, now=NOW_TS) is False
    assert (pace_dir / BUSY_FILE).read_text(encoding="utf-8") == existing


def test_oversized_or_non_regular_source_is_refused(tmp_path: Path) -> None:
    big = tmp_path / "huge.json"
    big.write_bytes(b" " * (MAX_SOURCE_BYTES + 1))
    pace_dir = _init_pace_dir(tmp_path, big)
    assert export_busy(pace_dir, now=NOW_TS) is False
    assert not (pace_dir / BUSY_FILE).exists()

    # Directory as source path is not a regular file.
    dir_src = tmp_path / "a_dir"
    dir_src.mkdir()
    save_config(pace_dir, PaceConfig(calendar_source_path=str(dir_src)))
    assert export_busy(pace_dir, now=NOW_TS) is False


@pytest.mark.parametrize(
    "payload",
    [
        {"written_at": NOW_TS, "spans": [], "extra": "nope"},  # extra top-level key refused
        {"written_at": NOW_TS, "spans": [], "calendar": "Work"},
        {"written_at": NOW_TS},  # missing spans
        {"written_at": True, "spans": []},  # bool timestamp refused
        {"written_at": NOW_TS - 15 * 60.0 - 1.0, "spans": []},  # stale > 15m
        {"written_at": NOW_TS + 61.0, "spans": []},  # future > 1m
        {"written_at": NOW_TS, "spans": [[NOW_TS, NOW_TS + 60.0, "title"]]},  # extra span field
        {"written_at": NOW_TS, "spans": [{"start": NOW_TS, "end": NOW_TS + 60.0}]},
        {"written_at": NOW_TS, "spans": [[NOW_TS + 60.0, NOW_TS]]},  # end < start
        {"written_at": NOW_TS, "spans": [[True, NOW_TS + 60.0]]},  # bool endpoint
    ],
)
def test_read_busy_json_refuses_extra_fields_and_invalid_files(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    pace_dir = tmp_path / "pace"
    pace_dir.mkdir()
    (pace_dir / BUSY_FILE).write_text(json.dumps(payload), encoding="utf-8")
    assert read_busy_json(pace_dir, now=NOW_TS) is None


def test_busy_json_refuses_symlinks_on_read_and_write(tmp_path: Path) -> None:
    src = _write_source(tmp_path / "src.json", [])
    pace_dir = _init_pace_dir(tmp_path, src)
    victim = tmp_path / "victim.json"
    victim.write_text(json.dumps({"written_at": NOW_TS, "spans": []}), encoding="utf-8")
    (pace_dir / BUSY_FILE).symlink_to(victim)

    # Read refuses symlink.
    assert read_busy_json(pace_dir, now=NOW_TS) is None
    # Export refuses symlink and never writes through it.
    with pytest.raises(ValueError, match="symlink"):
        export_busy(pace_dir, now=NOW_TS)
    assert json.loads(victim.read_text(encoding="utf-8")) == {"written_at": NOW_TS, "spans": []}


def test_exporter_refuses_without_marker_and_skips_when_pace_is_off(tmp_path: Path) -> None:
    src = _write_source(tmp_path / "src.json", [])
    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()
    with pytest.raises(ValueError, match="marker"):
        export_busy(unmarked, source=JsonFileSource(src), now=NOW_TS)
    assert not (unmarked / BUSY_FILE).exists()

    # When pace is off (including after off + forget), exporter writes nothing.
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True
    assert (pace_dir / BUSY_FILE).exists()

    with PaceStore(pace_dir) as store:
        from ypka.pace import State

        store.save_state(State(), paused_until=None, active_nudge_id=None, off=True)

    assert forget(pace_dir) is True
    assert not (pace_dir / BUSY_FILE).exists()
    assert export_busy(pace_dir, now=NOW_TS + 60.0) is False
    assert not (pace_dir / BUSY_FILE).exists()


def test_forget_deletes_busy_json_and_tmp_files(tmp_path: Path) -> None:
    src = _write_source(tmp_path / "src.json", [])
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True
    (pace_dir / f"{BUSY_FILE}.tmp.12345").write_text("{", encoding="utf-8")

    # Even with no pace.db, forget removes busy.json + .tmp and returns True.
    assert forget(pace_dir) is True
    assert not (pace_dir / BUSY_FILE).exists()
    assert not (pace_dir / f"{BUSY_FILE}.tmp.12345").exists()
    # settings.toml and .ypka-pace remain intact.
    assert load_config(pace_dir).calendar_source_path == str(src)


def test_cli_export_prints_fixed_error_text_without_leaking_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_dir = tmp_path / "CANARY_FOLDER_NAME"
    secret_dir.mkdir()
    rc = export_main(["--dir", str(secret_dir)], now=NOW_TS)
    assert rc == 2
    err = capsys.readouterr().err
    assert "CANARY_FOLDER_NAME" not in err
    assert "invalid configuration or folder" in err


def test_loop_never_opens_source_file_reads_only_busy_json_and_updates_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meeting_start = NOW_DT + timedelta(minutes=55)
    meeting_end = NOW_DT + timedelta(minutes=85)
    src = _write_source(
        tmp_path / "SECRET_CALENDAR_SOURCE.json",
        [_event(meeting_start, meeting_end)],
    )
    pace_dir = _init_pace_dir(tmp_path, src, settings=Settings(quiet_hours=None))

    # Run exporter in advance (separate step/process) to populate busy.json.
    assert export_busy(pace_dir, now=NOW_TS) is True

    # Poison both builtins.open and os.open against ever touching the source file during Loop.
    real_open = builtins.open
    real_os_open = os.open

    def guard_open(file: object, *args: object, **kwargs: object) -> object:
        if "SECRET_CALENDAR_SOURCE" in str(file):
            raise AssertionError("Loop must never open calendar_source_path")
        return real_open(file, *args, **kwargs)  # type: ignore[call-overload]

    def guard_os_open(path: object, *args: object, **kwargs: object) -> int:
        if "SECRET_CALENDAR_SOURCE" in str(path):
            raise AssertionError("Loop must never os.open calendar_source_path")
        return real_os_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "open", guard_open)
    monkeypatch.setattr(os, "open", guard_os_open)

    class _LoopSignals(MacSignals):
        def __init__(self, directory: Path) -> None:
            # Skip SleepMeter() (macOS CLOCK_UPTIME_RAW) so this test runs on Linux CI too,
            # while still exercising MacSignals.busy() verbatim.
            self._dir = directory

        def idle_seconds(self) -> float:
            return 0.0

        def is_locked(self) -> bool:
            return False

        def slept_since_last_look(self) -> float:
            return 0.0

    class _FakeNudger:
        def __init__(self) -> None:
            self.shown: list[str] = []

        def show(self, rule: str, nudge_id: str) -> bool:
            self.shown.append(rule)
            return True

        def recall(self, nudge_id: str) -> bool:
            return True

    nudger = _FakeNudger()
    loop = Loop(
        pace_dir,
        _LoopSignals(pace_dir),
        nudger=lambda: nudger,  # type: ignore[arg-type,return-value]
        tz=EST,
    )

    # First tick: busy.json is fresh -> status shows calendar connected.
    loop.round(NOW_TS)
    assert "calendar: connected (busy/free only)" in status(pace_dir, now=NOW_TS, tz=EST)

    # Advance 50 minutes (re-exporting busy.json every 10 minutes as a scheduled job would):
    # at minute 50, meeting starts in 5 minutes (< 15m before-busy buffer) -> nudge is HELD!
    for m in range(1, 51):
        t = NOW_TS + m * 60.0
        if m % 10 == 0:
            monkeypatch.undo()
            _write_source(
                src,
                [_event(meeting_start, meeting_end)],
                generated_at=_iso(NOW_DT + timedelta(minutes=m)),
            )
            assert export_busy(pace_dir, now=t) is True
            monkeypatch.setattr(builtins, "open", guard_open)
            monkeypatch.setattr(os, "open", guard_os_open)
        loop.round(t)
    assert nudger.shown == []

    # Stop exporting so busy.json ages past 15 minutes -> pace falls back to input alone and
    # status reports calendar unavailable.
    stale_t = NOW_TS + 66 * 60.0
    for m in range(51, 67):
        loop.round(NOW_TS + m * 60.0)
    assert "calendar: unavailable (working from input alone)" in status(
        pace_dir, now=stale_t, tz=EST
    )
    assert nudger.shown == ["first"]
    assert pace_cli.main(["--dir", str(pace_dir), "status"], now=stale_t, tz=EST) == 0


def test_custom_source_adapter_interface_clips_and_merges_for_future_sources(
    tmp_path: Path,
) -> None:
    """Proves a second source (e.g. future gog freebusy) plugs in cleanly with defense-in-depth."""

    class _FreeBusySource:
        def read(
            self, now: float, *, excluded_calendars: Collection[str] = ()
        ) -> SourceResult | None:
            return SourceResult(
                generated_at=now - 30.0,
                spans=(
                    BusySpan(now + 600.0, now + 1800.0),
                    BusySpan(now + 1200.0, now + 2400.0),
                    BusySpan(now, now + 25 * 3600.0),  # >= 24h dropped by exporter too
                ),
            )

    pace_dir = _init_pace_dir(tmp_path)
    assert export_busy(pace_dir, source=_FreeBusySource(), now=NOW_TS) is True
    assert read_busy_json(pace_dir, now=NOW_TS) == (BusySpan(NOW_TS + 600.0, NOW_TS + 2400.0),)


def test_long_meeting_kept_whole_does_not_count_as_break_on_restart(tmp_path: Path) -> None:
    """FR-021: a 3-hour meeting without input, pace restarted 2 hours in, is NOT a break."""
    from ypka.pace import PaceRules, Sample

    meeting_start = NOW_DT - timedelta(hours=2)
    meeting_end = NOW_DT + timedelta(hours=1)
    src = _write_source(
        tmp_path / "long_meeting.json",
        [_event(meeting_start, meeting_end)],
        generated_at=_iso(NOW_DT),
    )
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True

    spans = read_busy_json(pace_dir, now=NOW_TS)
    assert spans == (BusySpan(meeting_start.timestamp(), meeting_end.timestamp()),)

    # Cold-start restart 2 hours into the 3-hour meeting with 2 hours of idle time (no input).
    rules = PaceRules(tz=EST)
    rules.step(Sample(now=NOW_TS, idle_seconds=2 * 3600.0, busy=spans))
    assert rules.state.in_break is False
    assert rules.state.breaks_today == 0


def test_two_touching_14h_entries_merge_once_without_being_dropped(tmp_path: Path) -> None:
    """Review item 2: per-entry 24h cap applies before merging, not to a merged 28h stretch."""
    s1, e1 = NOW_DT - timedelta(hours=2), NOW_DT + timedelta(hours=12)
    s2, e2 = NOW_DT + timedelta(hours=12), NOW_DT + timedelta(hours=26)
    src = _write_source(
        tmp_path / "touching.json",
        [_event(s1, e1), _event(s2, e2)],
        generated_at=_iso(NOW_DT),
    )
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True
    assert read_busy_json(pace_dir, now=NOW_TS) == (BusySpan(s1.timestamp(), e2.timestamp()),)


def test_hostile_json_and_unknown_tilde_user_fail_closed_without_crashing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review item 3: OverflowError, RecursionError, huge int ValueError, and ~nosuchuser."""
    pace_dir = _init_pace_dir(tmp_path)
    busy_path = pace_dir / BUSY_FILE

    # 400-digit integer as written_at and as span endpoint -> OverflowError caught -> None.
    big_num = "9" * 400
    busy_path.write_text(f'{{"written_at": {big_num}, "spans": []}}', encoding="utf-8")
    assert read_busy_json(pace_dir, now=NOW_TS) is None
    busy_path.write_text(
        f'{{"written_at": {NOW_TS}, "spans": [[{NOW_TS}, {big_num}]]}}', encoding="utf-8"
    )
    assert read_busy_json(pace_dir, now=NOW_TS) is None

    # 5,000-digit integer -> Python int-str ValueError caught -> None.
    huge_int = "9" * 5000
    busy_path.write_text(f'{{"written_at": {huge_int}, "spans": []}}', encoding="utf-8")
    assert read_busy_json(pace_dir, now=NOW_TS) is None

    # Deeply nested JSON -> RecursionError caught -> None on both reader and exporter.
    nested = "[" * 50_000 + "]" * 50_000
    busy_path.write_text(nested, encoding="utf-8")
    assert read_busy_json(pace_dir, now=NOW_TS) is None

    bad_src = tmp_path / "nested.json"
    bad_src.write_text(nested, encoding="utf-8")
    save_config(pace_dir, PaceConfig(calendar_source_path=str(bad_src)))
    assert export_busy(pace_dir, now=NOW_TS) is False

    # ~nosuchuser in calendar_source_path -> RuntimeError caught, no traceback or path leak.
    save_config(pace_dir, PaceConfig(calendar_source_path="~no_such_user_canary_99999/cal.json"))
    assert export_main(["--dir", str(pace_dir)], now=NOW_TS) == 0
    err = capsys.readouterr().err
    assert "no_such_user_canary_99999" not in err
    assert "no fresh source" in err


def test_fifo_as_busy_json_or_source_does_not_hang(tmp_path: Path) -> None:
    """Review item 4: O_NONBLOCK prevents hanging on a FIFO with no writer."""
    pace_dir = _init_pace_dir(tmp_path)

    # FIFO as busy.json -> read_busy_json returns None immediately.
    busy_fifo = pace_dir / BUSY_FILE
    os.mkfifo(busy_fifo)
    assert read_busy_json(pace_dir, now=NOW_TS) is None
    busy_fifo.unlink()

    # FIFO as calendar source -> export_busy returns False immediately.
    src_fifo = tmp_path / "source.fifo"
    os.mkfifo(src_fifo)
    save_config(pace_dir, PaceConfig(calendar_source_path=str(src_fifo)))
    assert export_busy(pace_dir, now=NOW_TS) is False
    assert not busy_fifo.exists()


def test_off_command_and_nfr004_third_pause_delete_busy_json_and_tmp_files(
    tmp_path: Path,
) -> None:
    """FR-016: turning pace off (via command or NFR-004 3rd pause) deletes busy.json + .tmp*."""
    src = _write_source(tmp_path / "src.json", [])
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True
    tmp_leftover = pace_dir / f"{BUSY_FILE}.tmp.9999.abcd"
    tmp_leftover.write_text("{", encoding="utf-8")

    # Normal first pause does NOT turn pace off, so busy.json stays.
    assert (
        pace_cli.main(["--dir", str(pace_dir), "pause", "--minutes", "30"], now=NOW_TS, tz=EST) == 0
    )
    assert (pace_dir / BUSY_FILE).exists()
    assert pace_cli.main(["--dir", str(pace_dir), "resume"], now=NOW_TS + 60.0, tz=EST) == 0

    # Explicit `off` deletes both busy.json and leftover busy.json.tmp.*.
    assert pace_cli.main(["--dir", str(pace_dir), "off"], now=NOW_TS + 120.0, tz=EST) == 0
    assert not (pace_dir / BUSY_FILE).exists()
    assert not tmp_leftover.exists()

    # Resume, re-export on day 3 after 2 earlier pause days in the 7-day window ->
    # NFR-004 turns pace off and deletes busy.json + leftover .tmp.* too.
    day3_dt = NOW_DT + timedelta(days=2)
    day3_ts = day3_dt.timestamp()
    assert pace_cli.main(["--dir", str(pace_dir), "resume"], now=day3_ts, tz=EST) == 0
    _write_source(src, [], generated_at=_iso(day3_dt))
    assert export_busy(pace_dir, now=day3_ts) is True
    tmp_leftover_2 = pace_dir / f"{BUSY_FILE}.tmp"
    tmp_leftover_2.write_text("{", encoding="utf-8")
    with PaceStore(pace_dir) as store:
        # Today (NOW_DT) is already recorded; add NOW_DT + 1 day so day3_dt is the 3rd day.
        store.record_pause_day((NOW_DT + timedelta(days=1)).strftime("%Y-%m-%d"), "paused")

    assert (
        pace_cli.main(
            ["--dir", str(pace_dir), "pause", "--minutes", "60"],
            now=day3_ts + 60.0,
            tz=EST,
        )
        == 0
    )
    with PaceStore(pace_dir) as store:
        assert store.load_state().off is True
    assert not (pace_dir / BUSY_FILE).exists()
    assert not tmp_leftover_2.exists()
    assert load_config(pace_dir).calendar_source_path == str(src)


def test_daily_expire_deletes_busy_json_older_than_one_day_even_during_h1(
    tmp_path: Path,
) -> None:
    """FR-016: daily cleaning deletes busy.json > 1 day old, even while H1 holds rows."""
    src = _write_source(tmp_path / "src.json", [], generated_at=_iso(NOW_DT))
    pace_dir = _init_pace_dir(tmp_path, src)
    assert export_busy(pace_dir, now=NOW_TS) is True
    busy_path = pace_dir / BUSY_FILE

    # Exactly 1 day old: kept.
    with PaceStore(pace_dir) as store:
        store.expire(NOW_TS + 86_400.0, tz=EST)
    assert busy_path.exists()

    # More than 1 day old: deleted (even while H1 is active and holding decision rows).
    h1_cfg = PaceConfig(
        calendar_source_path=str(src),
        h1_active=True,
        h1_started_at=NOW_TS,
    )
    with PaceStore(pace_dir) as store:
        store.expire(NOW_TS + 86_401.0, config=h1_cfg, tz=EST)
    assert not busy_path.exists()

    # Corrupt busy.json + old leftover .tmp.* fall back to mtime and are deleted past 1 day;
    # a fresh .tmp.* is left alone; a symlink is never unlinked.
    busy_path.write_text("{corrupt", encoding="utf-8")
    old_tmp = pace_dir / f"{BUSY_FILE}.tmp.1111.aaaa"
    old_tmp.write_text("{", encoding="utf-8")
    fresh_tmp = pace_dir / f"{BUSY_FILE}.tmp.2222.bbbb"
    fresh_tmp.write_text("{", encoding="utf-8")
    os.utime(busy_path, (NOW_TS - 86_401.0, NOW_TS - 86_401.0))
    os.utime(old_tmp, (NOW_TS - 86_401.0, NOW_TS - 86_401.0))
    os.utime(fresh_tmp, (NOW_TS, NOW_TS))
    with PaceStore(pace_dir) as store:
        store.expire(NOW_TS, tz=EST)
    assert not busy_path.exists()
    assert not old_tmp.exists()
    assert fresh_tmp.exists()
    fresh_tmp.unlink()

    victim = tmp_path / "victim.json"
    victim.write_text("keep", encoding="utf-8")
    busy_path.symlink_to(victim)
    with PaceStore(pace_dir) as store:
        store.expire(NOW_TS + 2 * 86_400.0, tz=EST)
    assert busy_path.is_symlink()
    assert victim.read_text(encoding="utf-8") == "keep"
