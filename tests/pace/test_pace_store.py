"""Tests for pace P4: store, config, status, why, forget, public writer, and FR-015..FR-017."""

from __future__ import annotations

import dataclasses
import socket
import sqlite3
import stat
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import push_checks
from ypka.pace import (
    Busy,
    Decision,
    PaceConfig,
    PaceRules,
    PaceStore,
    PublicH1Summary,
    Sample,
    Settings,
    State,
    StepResult,
    StoreUnreadable,
    forget,
    format_public_h1,
    load_config,
    locked,
    save_config,
    status,
    why,
)
from ypka.pace import cli as pace_cli
from ypka.pace import config as pace_config
from ypka.pace.config import MIN_RETENTION_DAYS
from ypka.pace.store import ANNOYANCE_WINDOW_DAYS

ROOT = Path(__file__).parents[2]
BASE_TS = datetime(2026, 6, 15, 9, 0, tzinfo=UTC).timestamp()


def _decision(
    at: float,
    *,
    rule: str = "first",
    action: str = "send",
    delayed: bool = False,
    active_step: int = 50,
    breaks_today: int = 0,
) -> Decision:
    return Decision(
        at=at,
        rule=rule,  # type: ignore[arg-type]
        action=action,  # type: ignore[arg-type]
        delayed=delayed,
        active_step_minutes=active_step,
        breaks_today=breaks_today,
    )


# --- FR-015: schema, single-row state, hydration, break backfill, unknown gap ---------------


def test_store_schema_matches_spec_and_push_checks(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        db = sqlite3.connect(d / "pace.db")
        try:
            tables = {
                name
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert tables == set(push_checks.TABLES)
            for name in tables:
                cols = {row[1] for row in db.execute(f"PRAGMA table_info({name})")}
                assert cols == push_checks.TABLES[name]
            assert store._db.execute("PRAGMA secure_delete").fetchone() == (1,)
            assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            # Single-row constraint rejects id = 2.
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO current_state ("
                    " id, day, active_seconds, away_seconds, in_break, first_fired, firm_fired,"
                    " first_delayed, firm_delayed, nudge_on_screen, first_decisions_today,"
                    " firm_nudges_today, breaks_today, calendar_available, last_hold_reason, off"
                    ") VALUES (2, '2026-06-15', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, '', 0)"
                )
            # Mutual exclusion: cannot set both next_break and next_break_unknown = 1.
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO decisions VALUES (1000.0, 'first', 'sent', 0, 50, 0, 1200.0, 1)"
                )
        finally:
            db.close()
        assert store.decisions() == []


def test_state_round_trip_and_last_decision_hydration(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        st = State(
            day="2026-06-15",
            last_tick=BASE_TS + 3000,
            last_input_at=BASE_TS + 2995,
            active_seconds=3000.0,
            away_seconds=5.0,
            away_start=BASE_TS + 2995,
            first_fired=True,
            first_delayed=True,
            nudge_on_screen=True,
            first_decisions_today=2,
            breaks_today=1,
            pair_next="hold_back",
            calendar_available=True,
            last_hold_reason="",
        )
        dec = _decision(BASE_TS + 3000, rule="first", action="send", delayed=True, breaks_today=1)
        store.record_decision(dec, "sent")
        store.save_state(st, paused_until=BASE_TS + 6600, active_nudge_id="nudge-abc123", off=False)

        loaded = store.load_state()
        assert loaded.paused_until == BASE_TS + 6600
        assert loaded.active_nudge_id == "nudge-abc123"
        assert loaded.off is False
        assert loaded.state.day == "2026-06-15"
        assert loaded.state.active_seconds == 3000.0
        assert loaded.state.away_seconds == 5.0
        assert loaded.state.pair_next == "hold_back"
        assert loaded.state.calendar_available is True
        # Hydrated from decisions table (not duplicated in current_state):
        assert loaded.state.last_decision_rule == "first"
        assert loaded.state.last_decision_at == BASE_TS + 3000
        assert loaded.state.last_decision_action == "send"
        assert loaded.state.last_decision_delayed is True
        assert loaded.state.last_decision_active_step == 50


def test_save_state_and_apply_step_require_explicit_runtime_flags(tmp_path: Path) -> None:
    """Point 7: callers cannot accidentally clear a running pause or off flag by omitting kwargs."""
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        with pytest.raises(TypeError):
            store.save_state(State())  # type: ignore[call-arg]
        res = StepResult(decision=None, recall=False, break_started_at=None, why="waiting")
        with pytest.raises(TypeError):
            store.apply_step(BASE_TS, res, state=State())  # type: ignore[call-arg]


def test_instant_break_backfill_and_unknown_gap_nfr001(tmp_path: Path) -> None:
    """NFR-001: break completing after decision counts even if last input came just before;
    unknown gap in the 15-minute settlement window marks open decisions unknown."""
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        t_nudge = BASE_TS + 3000
        store.record_decision(_decision(t_nudge), "sent")
        updated = store.record_break(t_nudge - 5.0, detected_at=t_nudge + 300.0)
        assert updated == 1
        assert store.decisions()[0].next_break == t_nudge - 5.0
        assert store.decisions()[0].next_break_unknown is False

        t_old = BASE_TS + 10_000
        store.record_decision(_decision(t_old), "held back")
        t_open = BASE_TS + 12_000
        store.record_decision(_decision(t_open), "sent")

        marked = store.mark_unknown_gap(t_open + 600.0, t_open + 240.0)
        assert marked == 1

        store.record_break(t_open + 1800.0, detected_at=t_open + 2100.0)
        rows = store.decisions()
        assert rows[0].next_break == t_nudge - 5.0
        assert rows[0].next_break_unknown is False
        assert rows[1].next_break == t_open + 1800.0
        assert rows[1].next_break_unknown is False
        assert rows[2].next_break is None
        assert rows[2].next_break_unknown is True


def test_apply_step_integrates_with_pace_rules(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    rules = PaceRules(Settings(), tz=UTC, coin=lambda: True)
    with PaceStore(d) as store:
        for minute in range(52):
            now = BASE_TS + minute * 60.0
            res = rules.step(Sample(now=now, idle_seconds=5.0, busy=()))
            st_val = (
                ("held back" if res.decision.action == "hold_back" else "sent")
                if res.decision is not None
                else None
            )
            store.apply_step(
                now,
                res,
                state=rules.state,
                status=st_val,
                paused_until=None,
                active_nudge_id=None,
                off=False,
            )
        assert len(store.decisions()) == 1
        assert store.decisions()[0].status == "sent"
        assert store.decisions()[0].next_break is None

        for extra in range(1, 7):
            now = BASE_TS + (51 + extra) * 60.0
            res = rules.step(Sample(now=now, idle_seconds=5.0 + extra * 60.0, busy=()))
            store.apply_step(
                now,
                res,
                state=rules.state,
                status=None,
                paused_until=None,
                active_nudge_id=None,
                off=False,
            )
        assert store.decisions()[0].next_break is not None
        assert store.decisions()[0].next_break_unknown is False

        gap_res = StepResult(
            decision=None,
            recall=False,
            break_started_at=None,
            why="gap",
            unknown_gap=(BASE_TS + 10_000, BASE_TS + 10_400),
        )
        store.record_decision(_decision(BASE_TS + 9_900), "failed")
        store.apply_step(
            BASE_TS + 10_400,
            gap_res,
            state=rules.state,
            status=None,
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        assert store.decisions()[-1].status == "failed"
        assert store.decisions()[-1].next_break_unknown is True


# --- Review points 1, 2, 3: marker file, non-pace dir protection, forget lock ---------------


def test_stranger_directory_is_refused_and_never_modified(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Points 1 & 2: forget, pause, status, why, and expire refuse folders without .ypka-pace."""
    stranger = tmp_path / "other_project"
    stranger.mkdir(mode=0o755)
    stranger.chmod(0o755)
    (stranger / "lock").write_text("other app lock\n")
    logs = stranger / "logs"
    logs.mkdir(mode=0o755)
    other_log = logs / "2026-01-02.log"
    other_log.write_text("important unrelated log\n")
    other_settings = stranger / "settings.toml"
    other_settings.write_text("foreign = true\n")
    other_settings.chmod(0o644)

    for cmd in (["forget"], ["pause"], ["status"], ["why"], ["off"], ["resume"]):
        rc = pace_cli.main(["--dir", str(stranger), *cmd], now=BASE_TS, tz=UTC)
        assert rc == 2, (cmd, capsys.readouterr())

    # Nothing deleted and no permission changed!
    assert stat.S_IMODE(stranger.stat().st_mode) == 0o755
    assert stat.S_IMODE(other_settings.stat().st_mode) == 0o644
    assert (stranger / "lock").read_text() == "other app lock\n"
    assert other_log.read_text() == "important unrelated log\n"
    assert not (stranger / "pace.db").exists()
    assert not (stranger / ".ypka-pace").exists()

    # Even a directory holding only someone else's settings.toml is refused outside default_dir.
    only_settings = tmp_path / "other_settings_only"
    only_settings.mkdir(mode=0o755)
    sfile = only_settings / "settings.toml"
    sfile.write_text("other = 1\n")
    sfile.chmod(0o644)
    assert pace_cli.main(["--dir", str(only_settings), "status"], now=BASE_TS, tz=UTC) == 2
    assert stat.S_IMODE(sfile.stat().st_mode) == 0o644


def test_default_location_accepts_handwritten_settings_before_first_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 2: owner may write settings.toml by hand in default_dir before first run."""
    default_loc = tmp_path / "default_pace"
    default_loc.mkdir(mode=0o755)
    sfile = default_loc / "settings.toml"
    sfile.write_text("first_nudge_minutes = 45\n")
    sfile.chmod(0o644)
    monkeypatch.setattr(pace_config, "_builtin_default_dir", lambda: default_loc)

    # Read-only status accepts it and changes NO permissions!
    text = status(default_loc, now=BASE_TS, tz=UTC)
    assert "not started yet" in text
    assert stat.S_IMODE(default_loc.stat().st_mode) == 0o755
    assert stat.S_IMODE(sfile.stat().st_mode) == 0o644
    assert load_config(default_loc).settings.first_nudge_minutes == 45

    # First write adopts the directory, creates the marker, and tightens settings.toml to 0600.
    with PaceStore(default_loc):
        assert (default_loc / ".ypka-pace").is_file()
        assert stat.S_IMODE(default_loc.stat().st_mode) == 0o700
        assert stat.S_IMODE(sfile.stat().st_mode) == 0o600


def test_forget_takes_lock_keeps_marker_and_handles_ds_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Point 2 & 3: forget takes the lock, keeps settings, lock, and marker; a stray .DS_Store
    dropped after forget does not lock pace out of its own folder."""
    d = tmp_path / "pace"
    cfg = PaceConfig(
        settings=Settings(first_nudge_minutes=45, firm_nudge_minutes=85),
        excluded_calendars=("CANARY_SECRET_CAL",),
    )
    save_config(d, cfg)
    with PaceStore(d) as store:
        store.record_decision(_decision(BASE_TS), "sent")
        store.save_state(
            State(day="2026-06-15", last_tick=BASE_TS),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        store.log_event("started", now=BASE_TS, tz=UTC)

    # While lock is held, forget must raise Busy and NOT delete pace.db or lock.
    with locked(d, timeout=0.05):
        with pytest.raises(Busy):
            forget(d, timeout=0.05)
        assert (d / "pace.db").exists()
        assert (d / "lock").exists()
        assert (d / ".ypka-pace").exists()

    # Once unlocked, forget deletes store and logs, keeping settings, lock, and marker.
    assert forget(d, timeout=0.5) is True
    assert not (d / "pace.db").exists()
    assert not (d / "logs").exists()
    assert (d / ".ypka-pace").is_file()
    assert (d / "lock").exists()
    assert (d / "settings.toml").exists()
    assert load_config(d) == cfg

    # Finder drops a .DS_Store after forget: second forget says False, status & pause still work.
    (d / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    assert forget(d, timeout=0.5) is False
    assert "not started yet" in status(d, now=BASE_TS, tz=UTC)
    assert pace_cli.main(["--dir", str(d), "pause", "--minutes", "15"], now=BASE_TS, tz=UTC) == 0
    assert "paused for 15 minutes" in capsys.readouterr().out


def test_marker_written_atomically_once_and_empty_marker_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Marker is created atomically via os.replace, never rewritten once present, and an empty
    marker file still counts as valid."""
    import os

    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    d = tmp_path / "pace"
    pace_config.ensure_pace_dir(d)
    marker = d / ".ypka-pace"
    assert any(dst == marker for _, dst in replaced)
    first_stat = marker.stat()

    # Subsequent write commands must not reopen or rewrite the marker.
    replaced.clear()
    pace_config.ensure_pace_dir(d)
    with PaceStore(d):
        pass
    assert not any(dst == marker for _, dst in replaced)
    second_stat = marker.stat()
    assert second_stat.st_ino == first_stat.st_ino
    assert second_stat.st_mtime_ns == first_stat.st_mtime_ns

    # Even an empty marker still counts as a valid pace folder.
    marker.write_bytes(b"")
    assert pace_config.has_marker(d) is True
    assert "not started yet" in status(d, now=BASE_TS, tz=UTC)
    assert forget(d, timeout=0.5) is True


def test_forget_preserves_off_and_wipes_all_old_bytes(tmp_path: Path) -> None:
    """If pace was off, forget keeps it off in a fresh DB with zero old timestamps or bytes."""
    import struct

    d = tmp_path / "pace"
    with PaceStore(d) as store:
        store.record_decision(_decision(BASE_TS), "sent")
        store.record_pause_day("2026-06-15", "off")
        store.save_state(
            State(day="2026-06-15", last_tick=BASE_TS, last_input_at=BASE_TS, active_seconds=900.0),
            paused_until=None,
            active_nudge_id="old-nudge",
            off=True,
        )
        store.log_event("turned_off", now=BASE_TS, tz=UTC)

    assert forget(d, timeout=0.5) is True
    assert not (d / "logs").exists()
    assert "pace: off" in status(d, now=BASE_TS + 86_400.0, tz=UTC)
    assert "turned off" in why(d, now=BASE_TS + 86_400.0, tz=UTC).lower()

    raw = (d / "pace.db").read_bytes()
    assert b"2026-06-15" not in raw
    assert b"old-nudge" not in raw
    # Big-endian IEEE-754 float bytes (SQLite serializes REAL big-endian).
    assert struct.pack(">d", BASE_TS) not in raw

    with PaceStore(d) as store:
        assert store.decisions() == []
        assert store.paused_days() == []
        loaded = store.load_state()
        assert loaded.off is True
        assert loaded.state.last_tick is None
        assert loaded.state.day == ""

    # Second forget sees only off=True and no logs -> returns False, still off.
    assert forget(d, timeout=0.5) is False
    assert "pace: off" in status(d, now=BASE_TS + 86_400.0, tz=UTC)


# --- Review point 4 & 10: every settings key alone + control-char escaping ------------------


@pytest.mark.parametrize(
    "toml_line",
    [
        "break_minutes = 6",
        "first_nudge_minutes = 45",
        "firm_nudge_minutes = 95",
        "after_busy_minutes = 4",
        "before_busy_minutes = 12",
        "max_first_per_day = 5",
        "max_firm_per_day = 2",
        "quiet_hours = [23, 6]",
        "quiet_hours = []",
        "hold_back_pairs = true",
        "outcome_window_minutes = 12",
        "max_gap_minutes = 4",
        'excluded_calendars = ["Example"]',
        "retention_days = 21",
        "h1_active = true",
        "h1_scored_at = 1781514000.0",
    ],
)
def test_each_settings_key_alone_loads_cleanly(tmp_path: Path, toml_line: str) -> None:
    """Point 4: omitting excluded_calendars (or any other key) uses its default."""
    d = tmp_path / "pace"
    with PaceStore(d):
        pass
    (d / "settings.toml").write_text(toml_line + "\n")
    cfg = load_config(d)
    assert isinstance(cfg, PaceConfig)


def test_calendar_name_with_control_chars_round_trips(tmp_path: Path) -> None:
    """Point 10: carriage return and other control characters are escaped in settings.toml."""
    d = tmp_path / "pace"
    weird = 'Cal\rName\tWith\x07"Quotes"\\Slash'
    cfg = PaceConfig(excluded_calendars=(weird,))
    save_config(d, cfg)
    assert load_config(d) == cfg


# --- Review point 5: off persisted in current_state, status, why, cleared by resume ---------


def test_off_persists_across_restarts_until_resume(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Point 5: `off` persists in current_state, shown by status & why, cleared by resume."""
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=BASE_TS, active_seconds=1200.0),
            paused_until=None,
            active_nudge_id="n1",
            off=False,
        )

    assert pace_cli.main(["--dir", str(d), "off"], now=BASE_TS + 60, tz=UTC) == 0
    assert "turned off" in capsys.readouterr().out

    with PaceStore(d) as store:
        stored = store.load_state()
        assert stored.off is True
        assert stored.active_nudge_id is None

    st = status(d, now=BASE_TS + 120, tz=UTC)
    assert "pace: off" in st
    w = why(d, now=BASE_TS + 120, tz=UTC)
    assert "turned off" in w.lower()
    assert w.count(".") == 1

    assert pace_cli.main(["--dir", str(d), "resume"], now=BASE_TS + 180, tz=UTC) == 0
    _ = capsys.readouterr()
    assert "pace: running" in status(d, now=BASE_TS + 240, tz=UTC)
    assert "waiting" in why(d, now=BASE_TS + 240, tz=UTC).lower()


# --- Review point 6: expire clears old current_state (preserving off or running pause) ------


def test_expire_clears_old_current_state_and_preserves_off_or_active_pause(
    tmp_path: Path,
) -> None:
    """Point 6: current_state older than cutoff is cleared, keeping only off or running pause."""
    t_old = BASE_TS
    t_now = BASE_TS + 80 * 86_400.0

    # Case A: neither off nor paused -> current_state deleted completely.
    d1 = tmp_path / "pace1"
    with PaceStore(d1) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=t_old, last_input_at=t_old, active_seconds=900.0),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        deleted, _ = store.expire(t_now, config=PaceConfig(), tz=UTC)
        assert deleted == 1
        loaded = store.load_state()
        assert loaded.state.last_tick is None
        assert loaded.state.day == ""
        assert loaded.off is False

    # Case B: off=True and old last_tick -> old timestamps wiped, off=True kept.
    d2 = tmp_path / "pace2"
    with PaceStore(d2) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=t_old, last_input_at=t_old, active_seconds=900.0),
            paused_until=None,
            active_nudge_id="old",
            off=True,
        )
        deleted, _ = store.expire(t_now, config=PaceConfig(), tz=UTC)
        assert deleted == 1
        loaded = store.load_state()
        assert loaded.state.last_tick is None
        assert loaded.state.day == ""
        assert loaded.active_nudge_id is None
        assert loaded.off is True

    # Case C: running pause into the future -> old timestamps wiped, paused_until kept.
    d3 = tmp_path / "pace3"
    with PaceStore(d3) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=t_old, last_input_at=t_old),
            paused_until=t_now + 3600.0,
            active_nudge_id=None,
            off=False,
        )
        deleted, _ = store.expire(t_now, config=PaceConfig(), tz=UTC)
        assert deleted == 1
        loaded = store.load_state()
        assert loaded.state.last_tick is None
        assert loaded.paused_until == t_now + 3600.0


# --- Review points 8, 9, 11, 12: '?' in path, damaged DB, fixed log_event, lock wait --------


def test_question_mark_in_path_does_not_create_stray_file(tmp_path: Path) -> None:
    """Point 8: a '?' in the state directory path works read-only without creating stray files."""
    d = tmp_path / "pace?dir"
    with PaceStore(d) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=BASE_TS, active_seconds=600.0),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
    before = set(tmp_path.iterdir())
    text = status(d, now=BASE_TS + 60, tz=UTC)
    assert "pace: running" in text
    assert set(tmp_path.iterdir()) == before


def test_damaged_db_reports_unreadable_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Point 9: damaged pace.db is reported as unreadable (exit 1), never 'not started yet'."""
    d = tmp_path / "pace"
    with PaceStore(d):
        pass
    (d / "pace.db").write_bytes(b"not a sqlite database at all")

    with pytest.raises(StoreUnreadable):
        status(d, now=BASE_TS, tz=UTC)
    with pytest.raises(StoreUnreadable):
        why(d, now=BASE_TS, tz=UTC)

    for cmd in (["status"], ["why"], ["pause"], ["resume"], ["off"]):
        assert pace_cli.main(["--dir", str(d), *cmd], now=BASE_TS, tz=UTC) == 1
        err = capsys.readouterr().err
        assert "cannot be read" in err
        assert "not started yet" not in err


def test_log_event_rejects_freeform_strings(tmp_path: Path) -> None:
    """Point 11: log_event accepts only fixed vocabulary events so secrets cannot be logged."""
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        log_path = store.log_event("started", now=BASE_TS, tz=UTC)
        assert log_path.read_text() == "started\n"
        with pytest.raises(ValueError, match="unknown pace log event"):
            store.log_event("error on CANARY_CALENDAR", now=BASE_TS, tz=UTC)  # type: ignore[arg-type]


def test_locked_waits_for_releasing_holder(tmp_path: Path) -> None:
    """Point 12: pause / locked waits briefly for a releasing lock instead of failing at once."""
    d = tmp_path / "pace"
    with PaceStore(d):
        pass
    acquired = threading.Event()

    def holder() -> None:
        with locked(d, timeout=0.5):
            acquired.set()
            time.sleep(0.15)

    t = threading.Thread(target=holder)
    t.start()
    assert acquired.wait(timeout=1.0)
    with locked(d, timeout=1.0):
        pass
    t.join(timeout=2.0)

    # Still raises Busy if held past timeout.
    with locked(d, timeout=0.05), pytest.raises(Busy), locked(d, timeout=0.05):
        pass


# --- FR-016: permissions, Time Machine exclusion, retention, H1 retention -------------------


def test_permissions_0700_0600_and_symlink_refusal(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    save_config(d, PaceConfig(excluded_calendars=("CANARY_SECRET_CAL",)))
    with PaceStore(d) as store:
        log_path = store.log_event("started", now=BASE_TS, tz=UTC)
        with locked(d, timeout=0.5):
            assert stat.S_IMODE(d.stat().st_mode) == 0o700
            assert stat.S_IMODE((d / "settings.toml").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "pace.db").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "lock").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / ".ypka-pace").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "logs").stat().st_mode) == 0o700
            assert stat.S_IMODE(log_path.stat().st_mode) == 0o600

    link = tmp_path / "link_dir"
    link.symlink_to(d)
    with pytest.raises(ValueError, match="symlink"):
        PaceStore(link)


def test_retention_14_days_deletes_rows_and_logs_and_clears_hydrated_decision(
    tmp_path: Path,
) -> None:
    d = tmp_path / "pace"
    old_ts = BASE_TS
    new_ts = BASE_TS + 20 * 86_400.0
    with PaceStore(d) as store:
        store.record_decision(_decision(old_ts), "sent")
        store.record_pause_day("2026-06-15", "paused")
        store.save_state(
            State(day="2026-06-15", last_tick=old_ts),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        old_log = store.log_event("started", now=old_ts, tz=UTC)
        new_log = store.log_event("resumed", now=new_ts, tz=UTC)
        assert old_log.exists()
        assert new_log.exists()

        deleted_rows, deleted_logs = store.expire(new_ts, config=PaceConfig(), tz=UTC)
        assert deleted_rows == 3  # decision + paused_day + expired current_state
        assert deleted_logs == 1
        assert not old_log.exists()
        assert new_log.exists()
        assert store.decisions() == []
        assert store.paused_days() == []

        loaded = store.load_state()
        assert loaded.state.last_decision_at is None
        assert loaded.state.last_decision_rule is None

    assert b"2026-06-15" not in (d / "pace.db").read_bytes()


def test_retention_during_h1_keeps_until_14_days_after_scoring(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    t0 = BASE_TS
    t_day_40 = t0 + 40 * 86_400.0
    t_scored = t0 + 60 * 86_400.0
    with PaceStore(d) as store:
        store.record_decision(_decision(t0), "sent")
        store.record_decision(_decision(t_day_40), "held back")

        cfg_running = PaceConfig(h1_active=True, h1_started_at=t0, h1_scored_at=None)
        assert store.expire(t_scored, config=cfg_running, tz=UTC) == (0, 0)
        assert len(store.decisions()) == 2

        cfg_scored = PaceConfig(h1_active=True, h1_started_at=t0, h1_scored_at=t_scored)
        assert store.expire(t_scored + 13 * 86_400.0, config=cfg_scored, tz=UTC) == (0, 0)
        assert len(store.decisions()) == 2

        deleted_rows, _ = store.expire(t_scored + 14 * 86_400.0, config=cfg_scored, tz=UTC)
        assert deleted_rows == 2
        assert store.decisions() == []


# --- FR-002, FR-003, FR-012, NFR-004: settings privacy, status, why, annoyance --------------


def test_excluded_calendar_name_never_leaks(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    canary = "CANARY_MEDICAL_CALENDAR"
    save_config(d, PaceConfig(excluded_calendars=(canary,)))
    with PaceStore(d) as store:
        store.save_state(
            State(day="2026-06-15", last_tick=BASE_TS, calendar_available=False),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        store.log_event("started", now=BASE_TS, tz=UTC)

    st_text = status(d, now=BASE_TS, tz=UTC)
    why_text = why(d, now=BASE_TS, tz=UTC)
    assert "calendar: unavailable (working from input alone)" in st_text
    assert canary not in st_text
    assert canary not in why_text
    assert canary.encode() not in (d / "pace.db").read_bytes()
    for log_file in (d / "logs").glob("*.log"):
        assert canary not in log_file.read_text()

    (d / "settings.toml").write_text(f'excluded_calendars = ["{canary}"\n')
    with pytest.raises(ValueError, match="valid TOML") as exc_info:
        load_config(d)
    assert canary not in str(exc_info.value)


def test_status_reports_calendar_connected_and_nfr004_annoyance(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        store.save_state(
            State(
                day="2026-06-21",
                last_tick=BASE_TS + 6 * 86_400.0,
                active_seconds=1200.0,
                calendar_available=True,
            ),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
        store.record_pause_day("2026-06-15", "paused")
        store.record_pause_day("2026-06-18", "off")
        assert store.annoyance_triggered("2026-06-21") is False

        store.record_pause_day("2026-06-21", "paused")
        assert store.annoyance_triggered("2026-06-21") is True
        assert store.annoyance_triggered("2026-06-22") is False

    st_text = status(d, now=BASE_TS + 6 * 86_400.0, tz=UTC)
    assert "calendar: connected (busy/free only)" in st_text
    assert "NFR-004" in st_text
    why_text = why(d, now=BASE_TS + 6 * 86_400.0, tz=UTC)
    assert "3 or more days" in why_text
    assert why_text.count(".") == 1


def test_why_is_one_sentence_across_states(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    assert why(d).count(".") == 1
    assert "not run" in why(d).lower()

    with PaceStore(d) as store:
        store.record_decision(_decision(BASE_TS + 5400, rule="firm", active_step=90), "failed")
        store.save_state(
            State(
                day="2026-06-15",
                last_tick=BASE_TS + 5400,
                active_seconds=5400.0,
                first_fired=True,
                firm_fired=True,
                nudge_on_screen=False,
            ),
            paused_until=None,
            active_nudge_id=None,
            off=False,
        )
    msg = why(d, now=BASE_TS + 5400, tz=UTC)
    assert "delivery failed" in msg
    assert msg.count(".") == 1


# --- SPEC "What may be published" (D9) ------------------------------------------------------


def test_public_h1_writer_has_only_allowed_fields_and_passes_push_checks() -> None:
    field_names = {f.name for f in dataclasses.fields(PublicH1Summary)}
    assert field_names == {
        "outcome",
        "lift_points",
        "ci_low_points",
        "ci_high_points",
        "stopped_by_nfr004",
    }
    rendered = format_public_h1(
        PublicH1Summary(
            outcome="shown",
            lift_points=18.4,
            ci_low_points=6.2,
            ci_high_points=30.1,
            stopped_by_nfr004=False,
        )
    )
    problems = push_checks.check_file(
        ".specify/features/pace/reviews/h1-2026-12-30.md", rendered.encode("utf-8")
    )
    assert problems == []


# --- FR-017: zero network sockets, zero network tools, push_checks clean --------------------


def test_pace_module_passes_all_push_checks_statically() -> None:
    checked = 0
    for folder in ("src/ypka/pace", "tests/pace"):
        for path in sorted((ROOT / folder).glob("*.py")):
            rel = str(path.relative_to(ROOT))
            assert push_checks.check_file(rel, path.read_bytes()) == [], rel
            checked += 1
    assert checked >= 6


def test_full_p4_lifecycle_and_cli_open_no_network_or_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbid(*_: object, **__: object) -> None:
        raise AssertionError("network and subprocesses are forbidden (FR-017)")

    monkeypatch.setattr(socket, "socket", forbid)
    monkeypatch.setattr(socket, "create_connection", forbid)
    monkeypatch.setattr(subprocess, "Popen", forbid)

    d = tmp_path / "pace"
    save_config(d, PaceConfig())
    assert pace_cli.main(["--dir", str(d), "status"], now=BASE_TS, tz=UTC) == 0
    assert "not started yet" in capsys.readouterr().out

    assert pace_cli.main(["--dir", str(d), "pause", "--minutes", "30"], now=BASE_TS, tz=UTC) == 0
    assert "paused for 30 minutes" in capsys.readouterr().out

    assert pace_cli.main(["--dir", str(d), "why"], now=BASE_TS + 60, tz=UTC) == 0
    assert "paused" in capsys.readouterr().out.lower()

    assert pace_cli.main(["--dir", str(d), "resume"], now=BASE_TS + 120, tz=UTC) == 0
    assert "resumed" in capsys.readouterr().out

    assert pace_cli.main(["--dir", str(d), "off"], now=BASE_TS + 180, tz=UTC) == 0
    assert "turned off" in capsys.readouterr().out

    assert pace_cli.main(["--dir", str(d), "forget"], now=BASE_TS + 240, tz=UTC) == 0
    assert "deleted" in capsys.readouterr().out


def test_config_round_trip_and_validation(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    cfg = PaceConfig(
        settings=Settings(
            break_minutes=6,
            first_nudge_minutes=45,
            firm_nudge_minutes=85,
            after_busy_minutes=4,
            before_busy_minutes=12,
            max_first_per_day=5,
            max_firm_per_day=2,
            quiet_hours=None,
            hold_back_pairs=True,
            outcome_window_minutes=12,
            max_gap_minutes=4,
        ),
        excluded_calendars=("Example Personal",),
        retention_days=21,
        h1_active=True,
        h1_scored_at=BASE_TS,
    )
    save_config(d, cfg)
    assert load_config(d) == cfg

    (d / "settings.toml").write_text('unknown_key = "CANARY_VALUE"\n')
    with pytest.raises(ValueError, match="unknown setting key") as exc_info:
        load_config(d)
    assert "CANARY_VALUE" not in str(exc_info.value)


def test_retention_covers_the_days_that_the_annoyance_stop_looks_at() -> None:
    """NFR-004 counts pauses over 7 days, so nothing may expire before that."""
    assert MIN_RETENTION_DAYS >= ANNOYANCE_WINDOW_DAYS
    PaceConfig(retention_days=MIN_RETENTION_DAYS)
    with pytest.raises(ValueError, match="at least 7"):
        PaceConfig(retention_days=MIN_RETENTION_DAYS - 1)


@pytest.mark.parametrize("minutes", ["0", "-5", "10081", "9" * 400])
def test_pause_refuses_a_length_outside_one_minute_to_one_week(
    tmp_path: Path, minutes: str
) -> None:
    """A slip of the finger must neither crash nor pause for centuries; `off` is for longer."""
    d = tmp_path / "pace"
    assert pace_cli.main(["--dir", str(d), "pause", "--minutes", minutes], now=BASE_TS, tz=UTC) == 2
    assert not d.exists()


def test_an_empty_state_has_no_day() -> None:
    """`forget` tells "nothing but off" from real data by this default."""
    assert State().day == ""
