"""Boundary and C1 compliance tests for ypka.pace (FR-002, FR-017, D8, C1)."""

from __future__ import annotations

import ast
import dataclasses
import re
import sys
from pathlib import Path

import pytest

from ypka.pace import BusySpan

PACE_DIR = Path(__file__).resolve().parents[2] / "src" / "ypka" / "pace"
PACE_TEST_DIR = Path(__file__).resolve().parent

FORBIDDEN_IMPORTS = frozenset(
    {
        "socket",
        "urllib",
        "http",
        "ssl",
        "ftplib",
        "smtplib",
        "subprocess",
        "asyncio",
        "AppKit",
        "Quartz",
        "Cocoa",
        "ApplicationServices",
        "EventKit",
        "objc",
        "ctypes",
    }
)
# Only to start Apple's notification tool; the test below holds it to that.
ALLOWED_HERE = {"nudge.py": {"subprocess"}}


def _pace_files() -> list[Path]:
    files = sorted(PACE_DIR.glob("*.py"))
    assert files, f"no python files found under {PACE_DIR}"
    return files


def test_only_safe_stdlib_and_self_imports() -> None:
    for path in _pace_files():
        forbidden = FORBIDDEN_IMPORTS - ALLOWED_HERE.get(path.name, set())
        allowed_stdlib = set(sys.stdlib_module_names) - forbidden
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden, f"{path.name}: forbidden import {alias.name!r}"
                    assert root in allowed_stdlib or alias.name.startswith("ypka.pace"), (
                        f"{path.name}: disallowed import {alias.name!r}"
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                module = node.module or ""
                root = module.split(".")[0]
                assert root not in forbidden, f"{path.name}: forbidden import {module!r}"
                assert root in allowed_stdlib or module.startswith("ypka.pace"), (
                    f"{path.name}: disallowed from-import {module!r}"
                )


def test_nudge_starts_only_apples_notification_tool() -> None:
    tree = ast.parse((PACE_DIR / "nudge.py").read_text())
    uses = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and n.value.id == "subprocess"
    ]
    assert {u.attr for u in uses} == {"run", "DEVNULL", "SubprocessError"}
    runs = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and n.func in uses]
    assert len(runs) == 1
    command = runs[0].args[0]
    assert isinstance(command, ast.List)
    assert ast.literal_eval(command.elts[0]) == "/usr/bin/osascript"
    assert not any(k.arg == "shell" for k in runs[0].keywords)


def test_busy_span_has_only_start_and_end_fields() -> None:
    assert [f.name for f in dataclasses.fields(BusySpan)] == ["start", "end"]
    span = BusySpan(100.0, 200.0)
    with pytest.raises((AttributeError, TypeError)):
        span.title = "meeting"  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="end cannot precede start"):
        BusySpan(200.0, 100.0)
    with pytest.raises(ValueError, match="finite"):
        BusySpan(float("nan"), 100.0)


def test_no_home_paths_or_email_addresses_in_pace_files() -> None:
    home_re = re.compile(r"/Users/|/home/")
    mail_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    for directory in (PACE_DIR, PACE_TEST_DIR):
        for path in sorted(directory.glob("*.py")):
            text = path.read_text()
            if path.name == "test_pace_boundaries.py":
                continue
            assert not home_re.search(text), f"{path.name} contains a home directory path"
            assert not mail_re.search(text), f"{path.name} contains an email-like address"
