"""One round of the loop, and what a pause, ``off`` or ``forget`` in its middle does (FR-020)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ypka.pace import BusySpan, PaceConfig, PaceStore, Rule, Settings, save_config
from ypka.pace import cli as pace_cli
from ypka.pace.loop import Loop, only_one, run
from ypka.pace.signals import SignalUnavailable
from ypka.pace.store import Busy, locked

START = datetime(2026, 6, 15, 9, 0, tzinfo=UTC).timestamp()


class Person:
    """Works all the time unless told otherwise."""

    def __init__(self) -> None:
        self.idle = 0.0
        self.locked = False
        self.slept = 0.0
        self.asked = 0
        self.broken = False

    def idle_seconds(self) -> float:
        self.asked += 1
        if self.broken:
            raise SignalUnavailable("no answer")
        return self.idle

    def is_locked(self) -> bool:
        return self.locked

    def slept_since_last_look(self) -> float:
        slept, self.slept = self.slept, 0.0
        return slept

    def busy(self, now: float) -> tuple[BusySpan, ...] | None:
        return None


class Dog:
    def __init__(self, directory: Path) -> None:
        self.calls: list[tuple[str, str]] = []
        self.works = True
        self.meanwhile: Callable[[], object] = lambda: None
        self._dir = directory

    def show(self, rule: Rule, nudge_id: str) -> bool:
        with locked(self._dir, timeout=0.0):
            pass  # fails if the loop still holds the lock
        self.calls.append((rule, nudge_id))
        self.meanwhile()
        return self.works

    def recall(self, nudge_id: str) -> bool:
        with locked(self._dir, timeout=0.0):
            pass
        self.calls.append(("recall", nudge_id))
        return True


class Day:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.person = Person()
        self.dog = Dog(directory)
        self.loop = Loop(directory, self.person, nudger=lambda: self.dog, tz=UTC)
        self.now = START

    def minutes(self, count: int) -> None:
        for _ in range(count):
            self.loop.round(self.now)
            self.now += 60.0

    def away(self, count: int) -> None:
        for _ in range(count):
            self.person.idle += 60.0
            self.minutes(1)
        self.person.idle = 0.0

    def command(self, *words: str) -> int:
        return pace_cli.main(
            ["--dir", str(self.dir), *words], now=self.now, tz=UTC, nudger=lambda: self.dog
        )

    def store(self) -> PaceStore:
        return PaceStore(self.dir)

    @property
    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.dog.calls]

    @property
    def statuses(self) -> list[str]:
        with self.store() as store:
            return [d.status for d in store.decisions()]


@pytest.fixture
def day(tmp_path: Path) -> Day:
    return Day(tmp_path / "pace")


def test_a_nudge_is_sent_at_50_minutes_and_recalled_by_a_break(day: Day) -> None:
    day.minutes(50)
    assert day.kinds == []
    day.minutes(1)
    assert day.kinds == ["first"]
    assert day.statuses == ["sent"]

    day.away(6)

    assert day.kinds == ["first", "recall"]
    assert day.dog.calls[0][1] == day.dog.calls[1][1]
    with day.store() as store:
        assert store.load_state().active_nudge_id is None
        assert store.decisions()[0].next_break is not None


def test_the_nudge_at_90_minutes_replaces_the_first(day: Day) -> None:
    day.minutes(91)
    assert day.kinds == ["first", "recall", "firm"]
    assert day.dog.calls[1][1] == day.dog.calls[0][1] != day.dog.calls[2][1]


def test_a_nudge_that_could_not_be_handed_over_has_failed(day: Day) -> None:
    day.dog.works = False
    day.minutes(60)
    assert day.kinds == ["first"]
    assert day.statuses == ["failed"]
    with day.store() as store:
        stored = store.load_state()
    assert stored.active_nudge_id is None
    assert stored.state.nudge_on_screen is False


def test_a_nudge_held_back_is_stored_and_not_shown(tmp_path: Path) -> None:
    day = Day(tmp_path / "pace")
    save_config(
        day.dir,
        PaceConfig(
            settings=Settings(hold_back_pairs=True),
            h1_active=True,
            h1_started_at=START,
        ),
    )
    day.loop = Loop(day.dir, day.person, nudger=lambda: day.dog, tz=UTC, coin=lambda: False)
    day.minutes(60)
    assert day.kinds == []
    assert day.statuses == ["held back"]


@pytest.mark.parametrize("words", [("pause",), ("off",), ("forget",)])
def test_a_command_while_the_nudge_is_being_shown_wins(day: Day, words: tuple[str, ...]) -> None:
    day.dog.meanwhile = lambda: day.command(*words)
    day.minutes(51)

    assert day.kinds[0] == "first"
    assert day.kinds[-1] == "recall"
    assert {nudge_id for _, nudge_id in day.dog.calls} == {day.dog.calls[0][1]}
    with day.store() as store:
        stored = store.load_state()
        assert stored.active_nudge_id is None
        assert stored.off is (words == ("off",))
        assert (stored.paused_until is not None) is (words == ("pause",))
        assert [d.status for d in store.decisions()] == ([] if words == ("forget",) else ["sent"])
    day.minutes(5)
    assert day.kinds.count("first") == 1


@pytest.mark.parametrize("words", [("pause",), ("off",), ("forget",)])
def test_a_command_recalls_the_nudge_on_screen(day: Day, words: tuple[str, ...]) -> None:
    day.minutes(52)
    assert day.command(*words) == 0
    assert day.kinds == ["first", "recall"]


def test_a_crash_while_showing_does_not_nudge_twice(day: Day) -> None:
    def crash() -> None:
        raise KeyboardInterrupt

    day.dog.meanwhile = crash
    with pytest.raises(KeyboardInterrupt):
        day.minutes(51)
    assert day.statuses == ["failed"]

    day.dog.meanwhile = lambda: None
    day.now += 60.0
    day.loop = Loop(day.dir, day.person, nudger=lambda: day.dog, tz=UTC)
    day.minutes(10)
    assert day.kinds == ["first"]


def test_a_nudge_is_taken_back_if_the_store_stays_busy(
    day: Day, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_: object) -> bool:
        raise Busy

    monkeypatch.setattr(day.loop, "_settle", busy)
    with pytest.raises(Busy):
        day.minutes(51)
    assert day.kinds == ["first", "recall"]


def test_off_reads_nothing_and_resume_starts_from_zero(day: Day) -> None:
    day.minutes(40)
    day.command("off")
    asked = day.person.asked
    day.minutes(30)
    assert day.person.asked == asked

    day.command("resume")
    day.minutes(50)
    assert day.kinds == []
    day.minutes(1)
    assert day.kinds == ["first"]


def test_off_soon_after_a_nudge_leaves_its_outcome_unknown(day: Day) -> None:
    day.minutes(53)
    day.command("off")
    with day.store() as store:
        assert store.decisions()[0].next_break_unknown is True


def test_a_pause_ends_by_itself(day: Day) -> None:
    day.command("pause", "--minutes", "30")
    day.minutes(79)
    assert day.kinds == []
    day.minutes(1)
    assert day.kinds == ["first"]


def test_the_third_day_with_a_pause_turns_pace_off_once(
    day: Day, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(3):
        with day.store() as store:
            assert store.load_state().off is False
        day.command("pause")
        day.now += 86_400.0
    assert "more bother than help" in capsys.readouterr().out
    with day.store() as store:
        assert store.load_state().off is True

    day.command("resume")  # the answer: go on
    day.command("pause")
    with day.store() as store:
        assert store.load_state().off is False


def test_sleep_in_a_skipped_minute_is_not_lost(day: Day) -> None:
    day.minutes(20)
    day.person.slept, day.person.broken = 600.0, True
    day.now += 600.0
    with pytest.raises(SignalUnavailable):
        day.minutes(1)
    day.person.broken = False
    day.now += 60.0
    day.minutes(1)
    with day.store() as store:
        assert store.load_state().state.breaks_today == 1


def test_old_rows_go_without_anybody_asking(day: Day) -> None:
    day.minutes(51)
    day.now += 20 * 86_400.0
    day.minutes(1)
    assert day.statuses == []


def test_only_one_loop_runs(tmp_path: Path) -> None:
    with only_one(tmp_path / "pace"), pytest.raises(Busy), only_one(tmp_path / "pace"):
        pass


def test_run_goes_on_after_a_bad_minute_and_says_so_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    person, waits = Person(), []
    person.broken = True

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(tmp_path / "pace", signals=person, clock=lambda: START + 15.0, wait=wait)
    assert waits == [45.0, 45.0, 45.0]
    assert capsys.readouterr().err == "pace: a minute was skipped (SignalUnavailable)\n"


def test_pause_and_resume_in_one_minute_start_a_new_stretch(day: Day) -> None:
    day.minutes(52)
    day.command("pause")
    day.command("resume")
    with day.store() as store:
        stored = store.load_state()
    assert stored.state.active_seconds == 0.0
    assert stored.state.nudge_on_screen is False
    assert stored.state.last_tick is not None  # a break is still noticed while paused
    day.minutes(49)
    assert day.kinds == ["first", "recall"]


@pytest.mark.parametrize("word", ["pause", "off"])
def test_a_pause_changes_nothing_when_pace_is_off(
    day: Day, word: str, capsys: pytest.CaptureFixture[str]
) -> None:
    day.command("off")
    day.now += 86_400.0
    capsys.readouterr()
    assert day.command(word) == 0
    assert "already off" in capsys.readouterr().out
    with day.store() as store:
        assert store.load_state().paused_until is None
        assert len(store.paused_days()) == 1


def test_forget_while_showing_leaves_no_store_behind(day: Day) -> None:
    day.dog.meanwhile = lambda: day.command("forget")
    day.minutes(51)
    assert day.kinds[-1] == "recall"
    assert not (day.dir / "pace.db").exists()


def test_forget_recalls_the_nudge_it_deleted(day: Day, monkeypatch: pytest.MonkeyPatch) -> None:
    """A nudge that is stored just before ``forget`` gets the lock must not escape."""
    from ypka.pace import store as pace_store

    day.minutes(1)
    real, slipped_in = pace_store.locked, []

    def late(directory: Path, **more: float) -> object:
        if not slipped_in:
            slipped_in.append(True)
            with day.store() as store:
                stored = store.load_state()
                store.save_state(stored.state, paused_until=None, active_nudge_id="late", off=False)
        return real(directory, **more)

    monkeypatch.setattr(pace_store, "locked", late)
    day.command("forget")
    assert day.dog.calls == [("recall", "late")]


def test_run_survives_a_damaged_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def damaged(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    def stop(_: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Loop, "round", damaged)
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path / "pace", signals=Person(), clock=lambda: START, wait=stop)
    assert "OperationalError" in capsys.readouterr().err
