"""Showing a nudge and taking it back (FR-013, FR-014).

Two ways: NudgeHound's drop folder where there is one, otherwise a macOS notification. Neither
opens a socket (FR-017). A nudge says a fixed text and, for NudgeHound, a random id: no minutes,
no calendar, no name.

``True`` means handed over, not seen. The caller stores it as ``sent``, and ``False`` as ``failed``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ypka.pace.types import Rule

TEXTS: dict[Rule, str] = {
    "first": "Time for a short break?",
    "firm": "You have been at it for a long while. Please take a break now.",
}
OURS = re.compile(r"ypka-pace-(\d{19})-[0-9a-f]{16}\.json(\.tmp)?")
ORPHAN_SECONDS = 60
PICKUP_SECONDS = 3.0
"""NudgeHound looks once a second."""
POLL_SECONDS = 0.1


class Nudger(Protocol):
    def show(self, rule: Rule, nudge_id: str) -> bool:
        """May take PICKUP_SECONDS, or the notification's timeout: don't hold the store's lock."""
        ...

    def recall(self, nudge_id: str) -> bool: ...


def new_id() -> str:
    return secrets.token_hex(8)


def file_name(*, now_ns: int | None = None) -> str:
    """One per call, as a recall may come while a show still waits. The time comes first because
    NudgeHound reads in the order of names, and a recall read before its nudge would do nothing."""
    return f"ypka-pace-{now_ns or time.time_ns():019d}-{secrets.token_hex(8)}.json"


def nudgehound_folder() -> Path:
    """The default. A moved folder has to be passed in: it is named in NudgeHound's config, next
    to its token, and pace has no business reading that."""
    return Path.home() / "Library" / "Application Support" / "NudgeHound" / "drop"


def pick(folder: Path | None = None) -> Nudger:
    folder = folder or nudgehound_folder()
    return DropFolder(folder) if folder.is_dir() else MacNotification()


class DropFolder:
    """NudgeHound moves a file it has read to ``done`` or ``rejected`` and keeps it there.
    Together they would be a log of nudges that outlives FR-016, so pace deletes its own."""

    def __init__(self, folder: Path, *, wait: Callable[[float], None] = time.sleep) -> None:
        self._folder = folder
        self._wait = wait

    def show(self, rule: Rule, nudge_id: str) -> bool:
        return self._hand_over(
            {
                "kind": "break",
                "message": TEXTS[rule],
                "urgency": "normal",  # "high" gets through a snooze
                "source": "pace",
                "id": nudge_id,
                "escalate": False,
            }
        )

    def recall(self, nudge_id: str) -> bool:
        return self._hand_over({"recall": nudge_id})

    def _hand_over(self, body: dict[str, object]) -> bool:
        name = file_name()
        waiting, done, rejected = (self._folder / d / name for d in ("", "done", "rejected"))
        try:
            self._sweep()
            self._write(waiting, json.dumps(body).encode())
            for _ in range(round(PICKUP_SECONDS / POLL_SECONDS)):
                self._wait(POLL_SECONDS)
                if done.exists() or rejected.exists():
                    break
            # Still there: NudgeHound isn't running. Left behind, the dog would come hours late.
            waiting.unlink(missing_ok=True)
            picked_up = done.exists()  # also when that was in the last moment
            done.unlink(missing_ok=True)
            rejected.unlink(missing_ok=True)
        except OSError:
            return False
        return picked_up

    def _sweep(self) -> None:
        """Delete what a killed run left. The name is the proof that it is pace's."""
        oldest = time.time_ns() - ORPHAN_SECONDS * 10**9
        for folder in (self._folder, self._folder / "done", self._folder / "rejected"):
            for path in folder.iterdir() if folder.is_dir() else ():
                match = OURS.fullmatch(path.name)
                if match and int(match[1]) < oldest:
                    path.unlink(missing_ok=True)

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        """Whole or not at all: NudgeHound reads any ``.json`` it sees."""
        part = path.with_name(f"{path.name}.tmp")
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(data)
            part.replace(path)
        except OSError:
            part.unlink(missing_ok=True)
            raise


class MacNotification:
    """Apple's own ``osascript``, so a stranger needs to install nothing (NFR-005)."""

    def show(self, rule: Rule, nudge_id: str) -> bool:
        # Only fixed texts without quotes may go in here: this is AppleScript source.
        script = f'display notification "{TEXTS[rule]}" with title "Pace"'
        try:
            subprocess.run(  # noqa: S603
                ["/usr/bin/osascript", "-e", script],
                check=True,
                timeout=10,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def recall(self, nudge_id: str) -> bool:
        """``osascript`` can't take a notification back. It may stay until it is dismissed."""
        return False
