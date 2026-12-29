"""The run that nobody starts by hand (DESIGN 8, S5b). launchd starts it every hour. It collects
each time, since SeeSaw keeps a memo for 24 hours only, and writes one page a day.

Each half runs as a program of its own, so that a secret tool that fails, a crash or a hang is
noticed here too. Nothing that is printed or shown holds captured text.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import datetime, time
from pathlib import Path

from ypka.digest import saved
from ypka.digest.store import private_dir

BUSY = 3
"""The exit code of a digest command that found another run in progress. Not a failure."""
NOT_STARTED = 127
TIMED_OUT = 124
TIMEOUT_S = {"collect": 600.0, "page": 3600.0}
REPORT_AT = 2
"""Failures in a row before the owner is told: the next hour often mends a single one, and
nothing is lost meanwhile."""
REMIND_EVERY = 24
"""And again after this many more, about a day of them: memos are being lost by then."""
SAID = {
    "collect": "Two runs in a row could not save SeeSaw's memos. SeeSaw keeps them 24 hours.",
    "page": "Two runs in a row did not finish today's page. What was saved is kept 48 hours.",
}

Run = Callable[[Sequence[str], float], int]
Tell = Callable[[str], bool]


def due(pages: Path, now: datetime, at: time) -> bool:
    """No page since ``at`` today, whoever started it."""
    start = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if now < start:
        return False
    newest = saved.names(pages)[:1]
    return not newest or saved.made_ms(newest[0]) < start.timestamp() * 1000


def tick(
    directory: Path, digest: Sequence[str], *, now: datetime, at: time, run: Run, tell: Tell
) -> int:
    """``digest`` is the command that ``collect`` or ``page`` is added to."""
    failed = None
    for part in ("collect", "page"):
        if part == "page" and not due(directory / "pages", now, at):
            break
        code = run([*digest, part], TIMEOUT_S[part])
        if code == BUSY:
            return 0  # the next hour looks again; an earlier failure still counts
        if code:
            failed = part
            print(f"{part} failed ({code})", flush=True)
            break
    streak = directory / "daily-failures"
    if failed is None:
        streak.unlink(missing_ok=True)
        return 0
    count = _count(streak) + 1
    if count % REMIND_EVERY == REPORT_AT and not tell(SAID[failed]):
        print("the owner could not be told; the next failure tries again", flush=True)
        count -= 1
    private_dir(directory)
    streak.write_text(str(count))
    return 1


def _count(streak: Path) -> int:
    try:
        return int(streak.read_text())
    except (OSError, ValueError):
        return 0


def run_child(command: Sequence[str], timeout: float) -> int:
    """Its exit code. A run that hangs is ended with all that it started: launchd starts no other
    while one is there."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            child = subprocess.Popen(  # noqa: S603 - the owner's own command
                command, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True
            )
        except OSError as exc:
            print(f"cannot start {Path(command[0]).name} ({type(exc).__name__})", flush=True)
            return NOT_STARTED
        try:
            code = child.wait(timeout)
        except subprocess.TimeoutExpired:
            code = TIMED_OUT
        finally:  # also when this program is told to stop
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        for stream in (out, err):
            stream.seek(0)
        lines = out.read().decode(errors="replace").splitlines()
        lines += _safe(err.read().decode(errors="replace").splitlines())
    print("\n".join(lines), flush=True)
    return code


def _safe(lines: Sequence[str]) -> list[str]:
    """Our own messages, and where a crash was. The words of any other error can hold text."""
    kept = [line for line in lines if line.startswith(("ypka: ", '  File "'))]
    if left := len(lines) - len(kept):
        kept.append(f"({left} other line(s) of the error output are not shown)")
    return kept


def tell_owner(directory: Path, text: str) -> bool:
    """Through the owner's own program ``tell`` in the digest's directory, if there is one: macOS
    hides a notification while a Focus is on. It is not a setting, so that a config that cannot be
    read does not silence it."""
    program = directory / "tell"
    if program.exists():
        try:
            done = subprocess.run(  # noqa: S603 - the owner's, in a directory only they can write
                [program, text], stdin=subprocess.DEVNULL, capture_output=True, timeout=60
            )
            if done.returncode == 0:
                return True
            why = f"exit code {done.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            why = type(exc).__name__
        print(f"tell failed ({why}), so macOS shows it", flush=True)
    return notify(text)


def notify(text: str) -> bool:
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "ypka digest"\nend run'
    try:
        done = subprocess.run(  # noqa: S603
            ["/usr/bin/osascript", "-e", script, text], capture_output=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def own_command() -> str:
    """The ``ypka`` beside this Python: the same release, whatever PATH says."""
    return str(Path(sys.executable).with_name("ypka"))
