"""Showing and recalling a nudge, both ways (FR-013, FR-014, FR-016, FR-017)."""

from __future__ import annotations

import json
import socket
import stat
import subprocess
from pathlib import Path

import pytest

from ypka.pace.nudge import FILE_NAME, DropFolder, MacNotification, new_id, pick


class Hound:
    """Does what NudgeHound does with its folder, whenever pace waits."""

    def __init__(self, inbox: Path, *, answer: str = "done") -> None:
        self.inbox, self.answer = inbox, answer
        self.seen: list[dict[str, object]] = []
        self.modes: list[int] = []
        for name in ("done", "rejected"):
            (inbox / name).mkdir(parents=True)

    def __call__(self, _seconds: float) -> None:
        for file in self.inbox.glob("*.json"):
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


def test_an_old_file_in_done_does_not_count_as_picked_up(tmp_path: Path) -> None:
    (tmp_path / "drop" / "done").mkdir(parents=True)
    (tmp_path / "drop" / "done" / FILE_NAME).write_text("{}")
    assert DropFolder(tmp_path / "drop", wait=lambda _s: None).show("first", "a1") is False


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


def test_a_link_in_place_of_the_file_is_not_written_through(tmp_path: Path) -> None:
    hound = Hound(tmp_path / "drop")
    (tmp_path / "theirs").write_text("keep")
    (tmp_path / "drop" / f"{FILE_NAME}.tmp").symlink_to(tmp_path / "theirs")
    DropFolder(tmp_path / "drop", wait=hound).show("first", "a1")
    assert (tmp_path / "theirs").read_text() == "keep"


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
