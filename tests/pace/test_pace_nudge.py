"""Showing and recalling a nudge, both ways (FR-013, FR-014, FR-016, FR-017)."""

from __future__ import annotations

import json
import socket
import stat
import subprocess
import time
from pathlib import Path

import pytest

from ypka.pace.nudge import DropFolder, MacNotification, file_name, new_id, pick


class Hound:
    """Does what NudgeHound does with its folder, whenever pace waits."""

    def __init__(self, inbox: Path, *, answer: str = "done") -> None:
        self.inbox, self.answer = inbox, answer
        self.seen: list[dict[str, object]] = []
        self.modes: list[int] = []
        for name in ("done", "rejected"):
            (inbox / name).mkdir(parents=True)

    def __call__(self, _seconds: float) -> None:
        for file in sorted(self.inbox.glob("*.json")):
            self.seen.append(json.loads(file.read_text()))
            self.modes.append(stat.S_IMODE(file.stat().st_mode))
            file.replace(self.inbox / self.answer / file.name)


def files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*") if p.is_file())


def test_the_dog_is_asked_for_once_with_a_fixed_text_and_no_figures(tmp_path: Path) -> None:
    hound = Hound(tmp_path / "drop")
    nudger = DropFolder(tmp_path / "drop", wait=hound)
    assert nudger.show("first", "a1") is True
    assert nudger.show("firm", "b2") is True
    assert nudger.recall("b2") is True
    first, firm, recall = hound.seen
    assert set(first) == {"kind", "message", "urgency", "source", "id", "escalate"}
    assert first["escalate"] is False
    assert firm["escalate"] is False
    # "high" would get through a snooze the owner has set.
    assert first["urgency"] == firm["urgency"] == "normal"
    assert first["message"] != firm["message"]
    assert not any(c.isdigit() for c in f"{first['message']}{firm['message']}")
    assert (first["id"], firm["id"], recall) == ("a1", "b2", {"recall": "b2"})
    assert set(hound.modes) == {0o600}


@pytest.mark.parametrize("answer", ["done", "rejected"])
def test_no_trace_of_a_nudge_stays_in_the_folder(tmp_path: Path, answer: str) -> None:
    """NudgeHound keeps every file: with their times, they would be a log of nudges (FR-016)."""
    hound = Hound(tmp_path / "drop", answer=answer)
    (tmp_path / "drop" / "done" / "other.json").write_text("{}")
    assert DropFolder(tmp_path / "drop", wait=hound).show("first", "a1") is (answer == "done")
    assert files(tmp_path / "drop") == ["other.json"]


def test_a_nudge_nobody_picks_up_failed_and_cannot_come_late(tmp_path: Path) -> None:
    (tmp_path / "drop").mkdir()
    waits: list[float] = []
    nudger = DropFolder(tmp_path / "drop", wait=waits.append)
    assert nudger.show("first", "a1") is False
    assert files(tmp_path / "drop") == []
    assert 2.0 <= sum(waits) <= 5.0


def test_a_recall_during_a_show_is_not_lost_and_comes_after_it(tmp_path: Path) -> None:
    """`pause` in another process recalls while the loop still waits for its nudge."""
    hound = Hound(tmp_path / "drop")
    recalled: list[bool] = []

    def meanwhile(seconds: float) -> None:
        if not recalled:
            recalled.append(False)
            recalled[0] = DropFolder(tmp_path / "drop", wait=hound).recall("a1")
        hound(seconds)

    assert DropFolder(tmp_path / "drop", wait=meanwhile).show("first", "a1") is True
    assert recalled == [True]
    assert [("kind" in s, "recall" in s) for s in hound.seen] == [(True, False), (False, True)]
    assert files(tmp_path / "drop") == []


def test_names_sort_by_time_and_differ() -> None:
    names = [file_name() for _ in range(50)]
    assert names == sorted(names)
    assert len(set(names)) == 50


def test_what_a_killed_run_left_is_swept_and_nothing_else(tmp_path: Path) -> None:
    """In the inbox it would be a late dog, in ``done`` a trace of a nudge."""
    hound = Hound(tmp_path / "drop")
    old, new = file_name(now_ns=time.time_ns() - 61 * 10**9), file_name()
    theirs = ["ypka-pace-notes.json", f"x{old}", "a.txt"]
    for name in (old, new, *theirs):
        (tmp_path / "drop" / "done" / name).write_text("{}")
    (tmp_path / "drop" / old).write_text('{"kind":"break"}')
    (tmp_path / "drop" / f"{old}.tmp").write_text("{")
    assert DropFolder(tmp_path / "drop", wait=hound).show("first", "a1") is True
    assert [s["id"] for s in hound.seen] == ["a1"]
    assert files(tmp_path / "drop") == sorted([new, *theirs])


def test_a_write_that_breaks_off_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "drop").mkdir()

    def broken(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", broken)
    assert DropFolder(tmp_path / "drop", wait=lambda _s: None).show("first", "a1") is False
    assert files(tmp_path / "drop") == []


def test_a_file_picked_up_in_the_last_moment_counts(tmp_path: Path) -> None:
    hound = Hound(tmp_path / "drop")
    waits: list[float] = []

    def late(seconds: float) -> None:
        waits.append(seconds)
        if sum(waits) >= 2.9:
            hound(seconds)

    assert DropFolder(tmp_path / "drop", wait=late).show("first", "a1") is True


def test_a_missing_folder_failed(tmp_path: Path) -> None:
    nudger = DropFolder(tmp_path / "none", wait=lambda _s: None)
    assert nudger.show("first", "a1") is False
    assert nudger.recall("a1") is False
    assert not (tmp_path / "none").exists()


def test_a_notification_runs_apples_own_tool_with_a_fixed_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert MacNotification().show("first", "SECRETID") is True
    assert calls[0][0] == "/usr/bin/osascript"
    assert "SECRETID" not in " ".join(calls[0])


@pytest.mark.parametrize(
    "error",
    [OSError("x"), subprocess.TimeoutExpired("x", 1), subprocess.CalledProcessError(1, "x")],
)
def test_a_notification_that_cannot_be_handed_over_failed(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def run(*_: object, **__: object) -> None:
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert MacNotification().show("first", "a1") is False


def test_a_notification_cannot_be_recalled_and_says_so() -> None:
    assert MacNotification().recall("a1") is False


def test_the_dog_is_picked_only_where_nudgehound_is(tmp_path: Path) -> None:
    assert isinstance(pick(tmp_path / "drop"), MacNotification)
    (tmp_path / "drop").mkdir()
    assert isinstance(pick(tmp_path / "drop"), DropFolder)


def test_ids_are_random_and_short_enough_for_nudgehound() -> None:
    ids = {new_id() for _ in range(100)}
    assert len(ids) == 100
    assert all(8 <= len(i) <= 64 for i in ids)


def test_no_socket_is_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("socket opened")

    monkeypatch.setattr(socket, "socket", refuse)
    hound = Hound(tmp_path / "drop")
    assert DropFolder(tmp_path / "drop", wait=hound).show("first", new_id())
