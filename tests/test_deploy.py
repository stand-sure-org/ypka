"""The installer, with stand-ins for uv and pyxis, and a repository and a home of its own."""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ypka import cli
from ypka.pace import cli as pace_cli

REPO = Path(__file__).parent.parent
JOBS = {"email-recorder": "ypka-recorder", "digest": "ypka-digest", "pace": "ypka-pace"}


def test_the_manifest_gives_a_command_that_ypka_takes(monkeypatch):
    app = tomllib.loads((REPO / "packaging" / "digest.pyxis.toml").read_text())
    program, *arguments = app["app"]["arguments"]
    assert program == "~/.local/share/ypka-digest/current/.venv/bin/ypka"
    seen = []
    monkeypatch.setattr(cli, "_daily", lambda *a: seen.append(a) or 0)
    assert cli.main(arguments) == 0
    [(_, through, at)] = seen
    assert through == ["/opt/homebrew/bin/fnox", "exec", "--"]
    assert at.hour == 7
    assert app["launchd"]["start_calendar_interval"] == {"minute": 0}


def test_paces_manifest_gives_a_command_that_pace_takes(monkeypatch):
    app = tomllib.loads((REPO / "packaging" / "pace.pyxis.toml").read_text())
    python, *arguments = app["app"]["arguments"]
    assert python == "~/.local/share/ypka-pace/current/.venv/bin/python"
    assert arguments[:3] == ["-P", "-m", "ypka.pace"]
    seen = []
    monkeypatch.setattr(pace_cli, "run", lambda directory, **_: seen.append(directory))
    assert pace_cli.main(arguments[3:]) == 0
    assert len(seen) == 1
    assert app["launchd"]["keep_alive"] is True


@pytest.fixture
def mac(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("the installer is for macOS")
    tools, repo = tmp_path / "tools", tmp_path / "repo"
    for folder in (tools, tmp_path / "home", tmp_path / "pyxis"):
        folder.mkdir()
    for folder in ("deploy", "packaging"):
        shutil.copytree(REPO / folder, repo / folder)
    for name, body in {"uv": "exit 0", "deno": '[ ! -e "$FAKE/refuse" ]'}.items():
        (tools / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "$FAKE/calls"\n{body}\n')
        (tools / name).chmod(0o755)
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "--no-verify", "-m", "x")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def git(repo, *args):
    who = ["-c", "user.name=t", "-c", "user.email=t@x.test", "-c", "commit.gpgsign=false"]
    who += ["-c", "core.hooksPath=/dev/null"]
    subprocess.run(["git", "-C", str(repo), *who, *args], check=True)  # noqa: S603, S607


def deploy(mac, script, *args):
    env = {
        "HOME": str(mac / "home"),
        "PATH": f"{mac / 'tools'}:/usr/bin:/bin",
        "FAKE": str(mac),
        "PYXIS_SIGN": "ABC",
        "PYXIS_DIR": str(mac / "pyxis"),
    }
    command = [str(mac / "repo" / "deploy" / script), *args]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)  # noqa: S603
    return done.returncode, done.stdout + done.stderr


def pyxis_calls(mac):
    calls = (mac / "calls").read_text().splitlines() if (mac / "calls").exists() else []
    return [c for c in calls if c.startswith("deno")]


@pytest.mark.parametrize("job", JOBS)
def test_install_points_at_a_release_and_gives_pyxis_its_manifest(mac, job):
    code, out = deploy(mac, "app.sh", job, "install", "HEAD")
    assert code == 0, out
    current = mac / "home" / ".local" / "share" / JOBS[job] / "current"
    release = os.readlink(current)
    assert (Path(release) / ".ready").exists()
    want = f"deno task pyxis install {release}/packaging/{job}.pyxis.toml --sign ABC"
    assert pyxis_calls(mac) == [want]
    log = mac / "home" / "Library" / "Logs" / f"ypka-{job}.log"
    assert log.stat().st_mode & 0o777 == 0o600


def test_the_recorders_own_command_still_works(mac):
    assert deploy(mac, "email-recorder.sh", "install", "HEAD")[0] == 0
    assert "email-recorder.pyxis.toml" in pyxis_calls(mac)[0]
    assert deploy(mac, "email-recorder.sh", "remove") == (0, "It is not installed.\n")
    assert deploy(mac, "email-recorder.sh")[0] == 2


def test_an_install_that_pyxis_refuses_leaves_no_release_in_use(mac):
    (mac / "refuse").touch()
    code, out = deploy(mac, "app.sh", "digest", "install", "HEAD")
    assert code == 1
    assert "as it was" in out
    assert not (mac / "home" / ".local" / "share" / "ypka-digest" / "current").is_symlink()


def test_only_what_is_on_main_is_installed(mac):
    git(mac / "repo", "commit", "-q", "--no-verify", "--allow-empty", "-m", "y")
    code, out = deploy(mac, "app.sh", "digest", "install", "HEAD")
    assert (code, pyxis_calls(mac)) == (2, []), out


def test_remove_goes_through_pyxis_and_says_what_stays(mac):
    agents = mac / "home" / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "org.stand-sure.ypka-digest.plist").touch()
    code, out = deploy(mac, "app.sh", "digest", "remove")
    assert code == 0
    assert "digest directory" in out
    assert pyxis_calls(mac)[0].endswith("packaging/digest.pyxis.toml")


@pytest.mark.parametrize("args", [(), ("other", "install", "HEAD"), ("digest",)])
def test_a_wrong_call_changes_nothing(mac, args):
    assert deploy(mac, "app.sh", *args)[0] == 2
    assert not (mac / "calls").exists()
