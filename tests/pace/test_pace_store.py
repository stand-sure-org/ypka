"""Tests for pace P4: store, config, status, why, forget, public writer, and FR-015..FR-017."""

from __future__ import annotations

import dataclasses
import os
import socket
import sqlite3
import stat
import subprocess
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
    forget,
    format_public_h1,
    load_config,
    locked,
    save_config,
    status,
    why,
)
from ypka.pace import cli as pace_cli
from ypka.pace.store import _expire_logs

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
                    " firm_nudges_today, breaks_today, calendar_available, last_hold_reason"
                    ") VALUES (2, '2026-06-15', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, '')"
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
        store.save_state(st, paused_until=BASE_TS + 6600, active_nudge_id="nudge-abc123")

        loaded, paused_until, nudge_id = store.load_state()
        assert paused_until == BASE_TS + 6600
        assert nudge_id == "nudge-abc123"
        assert loaded.day == "2026-06-15"
        assert loaded.active_seconds == 3000.0
        assert loaded.away_seconds == 5.0
        assert loaded.pair_next == "hold_back"
        assert loaded.calendar_available is True
        # Hydrated from decisions table (not duplicated in current_state):
        assert loaded.last_decision_rule == "first"
        assert loaded.last_decision_at == BASE_TS + 3000
        assert loaded.last_decision_action == "send"
        assert loaded.last_decision_delayed is True
        assert loaded.last_decision_active_step == 50


def test_instant_break_backfill_and_unknown_gap_nfr001(tmp_path: Path) -> None:
    """NFR-001: break completing after decision counts even if last input came just before;
    unknown gap in the 15-minute settlement window marks open decisions unknown."""
    d = tmp_path / "pace"
    with PaceStore(d) as store:
        # Case 1: last input at 10:49:55, nudge at 10:50:00, break completes at 10:55:00.
        t_nudge = BASE_TS + 3000
        store.record_decision(_decision(t_nudge), "sent")
        updated = store.record_break(t_nudge - 5.0, detected_at=t_nudge + 300.0)
        assert updated == 1
        assert store.decisions()[0].next_break == t_nudge - 5.0
        assert store.decisions()[0].next_break_unknown is False

        # Case 2: decision whose 15-min window already closed before a gap stays cleanly no-break.
        t_old = BASE_TS + 10_000
        store.record_decision(_decision(t_old), "held back")
        # Case 3: decision whose 15-min window overlaps a gap becomes next_break_unknown = True.
        t_open = BASE_TS + 12_000
        store.record_decision(_decision(t_open), "sent")

        # Gap from t_open + 240s to t_open + 600s (also works if reversed by backward clock jump).
        marked = store.mark_unknown_gap(t_open + 600.0, t_open + 240.0)
        assert marked == 1

        # A later break must NOT overwrite next_break_unknown = 1.
        store.record_break(t_open + 1800.0, detected_at=t_open + 2100.0)
        rows = store.decisions()
        assert rows[0].next_break == t_nudge - 5.0
        assert rows[0].next_break_unknown is False
        # t_old had no break until t_open + 1800s; record_break filled its next_break (> 10m away).
        assert rows[1].next_break == t_open + 1800.0
        assert rows[1].next_break_unknown is False
        # t_open stayed unknown.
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
            store.apply_step(now, res, state=rules.state, status=st_val)
        assert len(store.decisions()) == 1
        assert store.decisions()[0].status == "sent"
        assert store.decisions()[0].next_break is None

        # Walk away immediately for 5 minutes -> break completes and backfills decision.
        for extra in range(1, 7):
            now = BASE_TS + (51 + extra) * 60.0
            res = rules.step(Sample(now=now, idle_seconds=5.0 + extra * 60.0, busy=()))
            store.apply_step(now, res, state=rules.state)
        assert store.decisions()[0].next_break is not None
        assert store.decisions()[0].next_break_unknown is False

        # Verify unknown gap integration via apply_step.
        gap_res = StepResult(
            decision=None,
            recall=False,
            break_started_at=None,
            why="gap",
            unknown_gap=(BASE_TS + 10_000, BASE_TS + 10_400),
        )
        store.record_decision(_decision(BASE_TS + 9_900), "failed")
        store.apply_step(BASE_TS + 10_400, gap_res, state=rules.state)
        assert store.decisions()[-1].status == "failed"
        assert store.decisions()[-1].next_break_unknown is True


# --- FR-016: permissions, retention, H1 retention, secure delete, forget --------------------


def test_permissions_0700_0600_and_symlink_refusal(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    save_config(d, PaceConfig(excluded_calendars=("CANARY_SECRET_CAL",)))
    with PaceStore(d) as store:
        log_path = store.log_event("started", now=BASE_TS, tz=UTC)
        with locked(d):
            assert stat.S_IMODE(d.stat().st_mode) == 0o700
            assert stat.S_IMODE((d / "settings.toml").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "pace.db").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "lock").stat().st_mode) == 0o600
            assert stat.S_IMODE((d / "logs").stat().st_mode) == 0o700
            assert stat.S_IMODE(log_path.stat().st_mode) == 0o600

    # Refuse symlink directory.
    link = tmp_path / "link_dir"
    link.symlink_to(d)
    with pytest.raises(ValueError, match="symlink"):
        PaceStore(link)


def test_retention_14_days_overwrites_rows_and_logs_and_clears_hydrated_decision(
    tmp_path: Path,
) -> None:
    d = tmp_path / "pace"
    old_ts = BASE_TS
    new_ts = BASE_TS + 20 * 86_400.0
    with PaceStore(d) as store:
        store.record_decision(_decision(old_ts), "sent")
        store.record_pause_day("2026-06-15", "paused")
        store.save_state(State(day="2026-06-15", last_tick=old_ts))
        old_log = store.log_event("CANARY_EXPIRED_LOG_TOKEN", now=old_ts, tz=UTC)
        new_log = store.log_event("recent event", now=new_ts, tz=UTC)
        assert old_log.exists()
        assert new_log.exists()

        deleted_rows, deleted_logs = store.expire(new_ts, config=PaceConfig(), tz=UTC)
        assert deleted_rows == 2
        assert deleted_logs == 1
        assert not old_log.exists()
        assert new_log.exists()
        assert store.decisions() == []
        assert store.paused_days() == []

        # Privacy bonus: expired decision does not linger in hydrated State,
        # and expired rows are overwritten out of raw pace.db bytes (FR-016).
        st, _, _ = store.load_state()
        assert st.last_decision_at is None
        assert st.last_decision_rule is None
        store.save_state(State(day="2026-07-05", last_tick=new_ts))

    assert b"2026-06-15" not in (d / "pace.db").read_bytes()


def test_retention_during_h1_keeps_until_14_days_after_scoring(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    t0 = BASE_TS
    t_day_40 = t0 + 40 * 86_400.0
    t_scored = t0 + 60 * 86_400.0
    with PaceStore(d) as store:
        store.record_decision(_decision(t0), "sent")
        store.record_decision(_decision(t_day_40), "held back")

        # While H1 runs (not scored yet), nothing expires even at day 60.
        cfg_running = PaceConfig(h1_active=True, h1_scored_at=None)
        assert store.expire(t_scored, config=cfg_running, tz=UTC) == (0, 0)
        assert len(store.decisions()) == 2

        # 13 days after scoring: still kept.
        cfg_scored = PaceConfig(h1_active=True, h1_scored_at=t_scored)
        assert store.expire(t_scored + 13 * 86_400.0, config=cfg_scored, tz=UTC) == (0, 0)
        assert len(store.decisions()) == 2

        # 14 days after scoring: rows older than retention_days are overwritten & deleted.
        deleted_rows, _ = store.expire(t_scored + 14 * 86_400.0, config=cfg_scored, tz=UTC)
        assert deleted_rows == 2
        assert store.decisions() == []


def test_forget_deletes_store_and_logs_but_preserves_settings(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    cfg = PaceConfig(
        settings=Settings(first_nudge_minutes=45, firm_nudge_minutes=85),
        excluded_calendars=("CANARY_SECRET_CAL",),
    )
    save_config(d, cfg)
    with PaceStore(d) as store:
        store.record_decision(_decision(BASE_TS), "sent")
        store.save_state(State(day="2026-06-15", last_tick=BASE_TS))
        store.log_event("some log line", now=BASE_TS, tz=UTC)

    assert forget(d) is True
    assert not (d / "pace.db").exists()
    assert not (d / "logs").exists()
    assert (d / "settings.toml").exists()
    assert load_config(d) == cfg
    # Second forget is an idempotent no-op.
    assert forget(d) is False


# --- FR-002, FR-003, FR-011, FR-012, NFR-004: settings privacy, status, why, annoyance ------


def test_excluded_calendar_name_never_leaks(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    canary = "CANARY_MEDICAL_CALENDAR"
    save_config(d, PaceConfig(excluded_calendars=(canary,)))
    with PaceStore(d) as store:
        store.save_state(State(day="2026-06-15", last_tick=BASE_TS, calendar_available=False))
        store.log_event("tick ok", now=BASE_TS, tz=UTC)

    st_text = status(d, now=BASE_TS, tz=UTC)
    why_text = why(d, now=BASE_TS, tz=UTC)
    assert "calendar: unavailable (working from input alone)" in st_text
    assert canary not in st_text
    assert canary not in why_text
    assert canary.encode() not in (d / "pace.db").read_bytes()
    for log_file in (d / "logs").glob("*.log"):
        assert canary not in log_file.read_text()

    # Corrupt TOML error must never echo the calendar name or raw TOML line.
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
            )
        )
        store.record_pause_day("2026-06-15", "paused")
        store.record_pause_day("2026-06-18", "off")
        assert store.annoyance_triggered("2026-06-21") is False

        store.record_pause_day("2026-06-21", "paused")
        assert store.annoyance_triggered("2026-06-21") is True
        # Window slides past 2026-06-15 on 2026-06-22 -> only 2 days in window.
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
            )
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


def test_locked_raises_busy_on_concurrent_lock(tmp_path: Path) -> None:
    d = tmp_path / "pace"
    with locked(d), pytest.raises(Busy), locked(d):
        pass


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

    # Unknown setting key rejected without leaking key value.
    (d / "settings.toml").write_text('unknown_key = "CANARY_VALUE"\n')
    with pytest.raises(ValueError, match="unknown setting key") as exc_info:
        load_config(d)
    assert "CANARY_VALUE" not in str(exc_info.value)


def test_forget_and_expiry_leave_files_that_pace_did_not_write(tmp_path: Path) -> None:
    """A mistyped --dir must not cost anyone their own logs."""
    logs = tmp_path / "logs"
    logs.mkdir()
    for name in ("notes.txt", "server.log", "2026-06-15.txt"):
        (logs / name).write_text("not pace's", encoding="utf-8")
    (logs / "2026-06-15.log").write_text("pace's", encoding="utf-8")

    os.utime(logs / "server.log", (0, 0))
    assert _expire_logs(tmp_path, cutoff=1e9, cutoff_day="2026-06-01") == 0
    forget(tmp_path)

    assert sorted(p.name for p in logs.iterdir()) == ["2026-06-15.txt", "notes.txt", "server.log"]
    assert (logs / "notes.txt").read_text(encoding="utf-8") == "not pace's"
