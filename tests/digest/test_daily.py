import os
import signal
import stat
import subprocess
import sys
import time as clock
from datetime import datetime, time

import pytest

from ypka.digest import daily
from ypka.digest.daily import BUSY, NOT_STARTED, TIMED_OUT, due, run_child, tick

SEVEN = time(7)


def at(hour, minute=0, day=2):
    return datetime(2026, 1, day, hour, minute).astimezone()


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


class Mac:
    """The two commands and the notification, with the exit code each command is to give."""

    def __init__(self, directory):
        self.directory, self.codes = directory, {}
        self.ran, self.told, self.can_tell = [], [], True

    def page(self, when):
        pages = self.directory / "pages"
        pages.mkdir(exist_ok=True)
        (pages / f"{when:%Y-%m-%d-%H%M%S}.json").write_text("{}")

    def hour(self, now):
        self.ran = []

        def run(command, timeout):
            part = command[-1]
            assert command == ["ypka", "digest", part]
            assert timeout > 0
            self.ran.append(part)
            code = self.codes.get(part, 0)
            if part == "page" and code == 0:
                self.page(now)
            return code

        def tell(text):
            self.told.append(text)
            return self.can_tell

        command = ["ypka", "digest"]
        return tick(self.directory, command, now=now, at=SEVEN, run=run, tell=tell)


def test_it_collects_every_hour_and_writes_one_page_a_day(mac):
    did = {}
    for day in (2, 3):
        for hour in range(24):
            assert mac.hour(at(hour, day=day)) == 0
            did[day, hour] = mac.ran
    assert all(ran[0] == "collect" for ran in did.values())
    assert [when for when, ran in did.items() if "page" in ran] == [(2, 7), (3, 7)]


def test_a_mac_that_wakes_late_writes_the_page_then(mac):
    mac.page(at(7, day=1))
    mac.hour(at(9, 20))
    assert mac.ran == ["collect", "page"]


@pytest.mark.parametrize(
    ("now", "made", "want"),
    [
        (at(6, 59), None, False),
        (at(7), None, True),
        (at(7), at(6, 59), True),
        (at(8), at(7), False),
        (at(8), at(7, 30), False),  # by hand
    ],
)
def test_due(mac, now, made, want):
    if made:
        mac.page(made)
    assert due(mac.directory / "pages", now, SEVEN) is want


def test_a_page_that_fails_is_tried_again_the_next_hour(mac):
    mac.codes["page"] = 1
    assert mac.hour(at(7)) == 1
    mac.codes.clear()
    assert mac.hour(at(8)) == 0
    assert mac.ran == ["collect", "page"]
    assert mac.told == []


def test_no_page_without_the_newest_memos(mac):
    mac.codes["collect"] = 1
    assert mac.hour(at(7)) == 1
    assert mac.ran == ["collect"]


def test_the_owner_is_told_once_for_failures_in_a_row(mac):
    mac.codes["page"] = 1
    for hour in range(7, 12):
        mac.hour(at(hour))
    assert mac.told == [daily.SAID["page"]]
    mac.codes.clear()
    mac.hour(at(12))
    mac.codes["collect"] = 2
    for hour in range(13, 17):
        mac.hour(at(hour))
    assert mac.told == [daily.SAID["page"], daily.SAID["collect"]]


def test_a_failure_that_lasts_for_days_is_told_once_a_day(mac):
    mac.codes["collect"] = 1
    for day in (2, 3, 4):
        for hour in range(24):
            mac.hour(at(hour, day=day))
    assert len(mac.told) == 3


def test_a_notification_that_fails_is_tried_again(mac):
    mac.codes["collect"], mac.can_tell = 1, False
    for hour in range(3):
        mac.hour(at(hour))
    mac.can_tell = True
    for hour in range(3, 6):
        mac.hour(at(hour))
    assert len(mac.told) == 3  # two in vain, then one that arrived


def test_another_run_in_progress_is_neither_a_failure_nor_a_success(mac):
    mac.codes["page"] = 1
    mac.hour(at(7))
    mac.codes["collect"] = BUSY
    assert mac.hour(at(8)) == 0
    assert mac.told == []
    mac.codes.pop("collect")
    mac.hour(at(9))
    assert len(mac.told) == 1


def test_a_streak_file_that_cannot_be_read_counts_as_none(mac):
    (mac.directory / "daily-failures").write_text("what")
    mac.codes["collect"] = 1
    assert mac.hour(at(1)) == 1
    assert mac.told == []


# telling the owner -------------------------------------------------------------------------------


@pytest.fixture
def shown(monkeypatch):
    """What macOS would show."""
    texts = []
    monkeypatch.setattr(daily, "notify", lambda text: texts.append(text) or True)
    return texts


def program(directory, body, mode=0o700):
    path = directory / "tell"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(mode)


def test_without_a_program_of_the_owners_macos_shows_it(tmp_path, shown):
    assert daily.tell_owner(tmp_path, "words")
    assert shown == ["words"]


def test_the_owners_program_gets_the_words_as_one_argument(tmp_path, shown):
    program(tmp_path, f'printf "%s|%s" "$#" "$1" > "{tmp_path}/got"')
    assert daily.tell_owner(tmp_path, "two words; $HOME")
    assert (tmp_path / "got").read_text() == "1|two words; $HOME"
    assert shown == []


@pytest.mark.parametrize(("body", "mode"), [("exit 1", 0o700), ("exit 0", 0o600)])
def test_a_program_that_fails_leaves_it_to_macos(tmp_path, shown, capsys, body, mode):
    program(tmp_path, body, mode)
    assert daily.tell_owner(tmp_path, "words")
    assert shown == ["words"]
    assert "tell failed" in capsys.readouterr().out


# the programs ----------------------------------------------------------------------------------


def python(code):
    return [sys.executable, "-c", code]


def test_a_child_gives_its_code_and_its_own_words(capsys):
    code = "import sys; print('3 saved'); print('ypka: no', file=sys.stderr); sys.exit(BUSY)"
    assert run_child(python(code.replace("BUSY", str(BUSY))), 20) == BUSY
    assert capsys.readouterr().out.splitlines() == ["3 saved", "ypka: no"]


def test_the_words_of_a_crash_are_not_shown_but_its_place_is(capsys):
    assert run_child(python("raise ValueError('private words')"), 20) == 1
    out = capsys.readouterr().out
    assert "private" not in out
    assert 'File "<string>", line 1' in out


def test_a_program_that_is_not_there(capsys, tmp_path):
    assert run_child([str(tmp_path / "fnox"), "exec"], 20) == NOT_STARTED
    assert "cannot start fnox" in capsys.readouterr().out


def gone(pid):
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        clock.sleep(0.05)
    return False


STARTS_ANOTHER = """
import pathlib, subprocess, sys, time
other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
path = pathlib.Path({path!r})
path.with_suffix(".new").write_text(str(other.pid))
path.with_suffix(".new").rename(path)
time.sleep(60)
"""


def test_a_run_that_hangs_is_ended_with_what_it_started(tmp_path):
    pid = tmp_path / "pid"
    assert run_child(python(STARTS_ANOTHER.format(path=str(pid))), 2) == TIMED_OUT
    assert gone(int(pid.read_text()))


def test_what_runs_ends_when_launchd_stops_the_job(tmp_path):
    pid, tool = tmp_path / "pid", tmp_path / "tool"
    tool.write_text(f"#!{sys.executable}\n{STARTS_ANOTHER.format(path=str(pid))}")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    main = "import sys; from ypka.cli import main; sys.exit(main(sys.argv[1:]))"
    job = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", main, "digest", "daily", "--through", str(tool)],
        env={**os.environ, "HOME": str(tmp_path)},
        stdout=subprocess.DEVNULL,
    )
    try:
        for _ in range(200):
            if pid.exists():
                break
            clock.sleep(0.05)
        job.send_signal(signal.SIGTERM)
        assert job.wait(10) == 143
    finally:
        job.kill()
    assert gone(int(pid.read_text()))
