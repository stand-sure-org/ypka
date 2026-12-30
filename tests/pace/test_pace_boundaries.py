"""Boundary and C1 compliance tests for ypka.pace (FR-002, FR-017, D8, C1)."""

from __future__ import annotations

import ast
import builtins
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
# Only to start Apple's notification tool, and to ask macOS for a few values. The tests below
# hold each file to that.
ALLOWED_HERE = {"nudge.py": {"subprocess"}, "signals.py": {"ctypes"}}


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


def _starts_only_osascript(source: str) -> bool:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    for n in nodes:
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] in {"subprocess", "os"}:
            return False
        if isinstance(n, ast.Import) and any(a.name == "subprocess" and a.asname for a in n.names):
            return False
    names = [n for n in nodes if isinstance(n, ast.Name) and n.id == "subprocess"]
    uses = [n for n in nodes if isinstance(n, ast.Attribute) and n.value in names]
    if len(uses) != len(names) or {u.attr for u in uses} - {"run", "DEVNULL", "SubprocessError"}:
        return False  # also catches ``sp = subprocess``
    runs = [n for n in nodes if isinstance(n, ast.Call) and n.func in uses]
    if len(runs) != 1 or len([u for u in uses if u.attr == "run"]) != 1:
        return False
    keywords = {k.arg for k in runs[0].keywords}
    args = runs[0].args
    return (
        keywords <= {"check", "timeout", "stdout", "stderr"}
        and len(args) == 1
        and isinstance(args[0], ast.List)
        and isinstance(args[0].elts[0], ast.Constant)
        and args[0].elts[0].value == "/usr/bin/osascript"
    )


def test_nudge_starts_only_apples_notification_tool() -> None:
    assert _starts_only_osascript((PACE_DIR / "nudge.py").read_text())


@pytest.mark.parametrize(
    "source",
    [
        "from subprocess import Popen",
        "import subprocess as sp",
        "import subprocess\nsp = subprocess\nsp.run(['x'])",
        "import subprocess\nr = subprocess.run\nr(['x'])",
        "import subprocess\nsubprocess.run(['/usr/bin/osascript'], executable='x')",
        "import subprocess\nsubprocess.run(['/usr/bin/osascript'], **more)",
        "import subprocess\nsubprocess.run(['/usr/bin/osascript'], shell=True)",
        "import subprocess\nsubprocess.run(['/usr/bin/nc'])",
        "from os import system",
    ],
)
def test_the_exception_cannot_be_stretched(source: str) -> None:
    assert not _starts_only_osascript(source)


C_LIBRARIES = {
    f"/System/Library/Frameworks/{name}.framework/{name}"
    for name in ("CoreGraphics", "CoreFoundation")
}
C_SIGNALS = {
    "imports": {"__future__", "ctypes", "math", "time", "collections.abc", "functools"},
    "names asked of the session": {b"CGSSessionScreenIsLocked", b"kCGSSessionOnConsoleKey"},
    # Every attribute in the file, so that a new C function can't come in unseen.
    "attributes": set(
        [
            "CDLL",
            "c_void_p",
            "c_double",
            "c_int32",
            "c_uint32",
            "c_ulong",
            "c_ubyte",
            "c_char_p",
            "restype",
            "argtypes",
            "CGEventSourceSecondsSinceLastEventType",
            "CGSessionCopyCurrentDictionary",
            "CFStringCreateWithCString",
            "CFDictionaryGetValue",
            "CFGetTypeID",
            "CFBooleanGetTypeID",
            "CFBooleanGetValue",
            "CFRelease",
            "isfinite",
            "clock_gettime",
            "CLOCK_MONOTONIC_RAW",
            "CLOCK_UPTIME_RAW",
            "_ask",
            "_last",
        ]
    ),
    "builtins": set(["RuntimeError", "OSError", "AttributeError", "float", "bool", "max", "tuple"]),
}


def _asks_macos_only_for_these(source: str) -> bool:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    imports = {a.name for n in nodes if isinstance(n, ast.Import) for a in n.names}
    imports |= {n.module or "" for n in nodes if isinstance(n, ast.ImportFrom)}
    if not imports <= C_SIGNALS["imports"]:
        return False
    if any(a.asname for n in nodes if isinstance(n, ast.Import | ast.ImportFrom) for a in n.names):
        return False
    if any(isinstance(n, ast.ImportFrom) and n.module == "ctypes" for n in nodes):
        return False
    if not {n.attr for n in nodes if isinstance(n, ast.Attribute)} <= C_SIGNALS["attributes"]:
        return False
    texts = {n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, bytes)}
    if not texts <= C_SIGNALS["names asked of the session"]:
        return False
    # ``library["name"]`` also finds a function, so square brackets are for types only.
    types = [n.annotation for n in nodes if isinstance(n, ast.arg | ast.AnnAssign) and n.annotation]
    types += [n.returns for n in nodes if isinstance(n, ast.FunctionDef) and n.returns]
    in_types = {id(m) for t in types for m in ast.walk(t)}
    names = {n.id for n in nodes if isinstance(n, ast.Name) and id(n) not in in_types}
    if not names & set(dir(builtins)) <= C_SIGNALS["builtins"]:
        return False
    if any(isinstance(n, ast.Subscript) and id(n) not in in_types for n in nodes):
        return False
    # A library is opened by the name of a constant that is set once, to one of the two paths.
    values: dict[str, list[object]] = {}
    for n in nodes:
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            values.setdefault(n.id, []).append(None)
    for n in tree.body:
        if (
            isinstance(n, ast.Assign)
            and isinstance(n.targets[0], ast.Name)
            and isinstance(n.value, ast.Constant)
        ):
            values[n.targets[0].id].append(n.value.value)
    good = {name for name, v in values.items() if len(v) == 2 and v[1] in C_LIBRARIES}
    opened = [n for n in nodes if isinstance(n, ast.Attribute) and n.attr == "CDLL"]
    in_types_or_called = [n for n in opened if id(n) not in in_types]
    calls = [n for n in nodes if isinstance(n, ast.Call) and n.func in in_types_or_called]
    return len(calls) == len(in_types_or_called) and all(
        not c.keywords
        and len(c.args) == 1
        and isinstance(c.args[0], ast.Name)
        and c.args[0].id in good
        for c in calls
    )


def test_signals_asks_macos_only_for_idle_time_and_the_lock() -> None:
    assert _asks_macos_only_for_these((PACE_DIR / "signals.py").read_text())


@pytest.mark.parametrize(
    "source",
    [
        "from ctypes import CDLL",
        "import ctypes as c",
        "import ctypes.util",
        "import ctypes\nctypes.cdll.x",
        "import ctypes\nctypes.CDLL('/usr/lib/libSystem.dylib')",
        "import ctypes\nlib.CGEventTapCreate()",
        "import ctypes\nlib.CGWindowListCopyWindowInfo()",
        "import ctypes\ngetattr(lib, 'CGEvent' + 'TapCreate')()",
        "import ctypes\nctypes.CDLL(None).system(b'x')",
        "import ctypes\nctypes.CDLL(None)",
        "import ctypes\nctypes.CDLL('libc.dylib').socket(2, 1, 0)",
        "import ctypes\nlib['CGEventTapCreate']()",
        "import ctypes\nlib.__getattr__('CGEventTapCreate')()",
        "import ctypes\nctypes.LibraryLoader(ctypes.CDLL).LoadLibrary('libc.dylib')",
        "import ctypes\nlib.CFStringCreateWithCString(None, b'kCGSSessionUserNameKey', 0)",
        "import ctypes\nlib.CFStringCreateWithCString(None, 'kCGSSession'.encode(), 0)",
        "import ctypes\nopen_it = ctypes.CDLL\nopen_it('x')",
        "import ctypes\nP = '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics'"
        "\nP = 'libc.dylib'\nctypes.CDLL(P)",
        "import ctypes\n__import__('os')",
        "from operator import attrgetter",
        "import ctypes\nlib.CFStringCreateWithCString(None, bytes('kCGSSession', 'utf-8'), 0)",
    ],
)
def test_the_c_exception_cannot_be_stretched(source: str) -> None:
    assert not _asks_macos_only_for_these(source)


def test_busy_span_has_only_start_and_end_fields() -> None:
    assert [f.name for f in dataclasses.fields(BusySpan)] == ["start", "end"]
    span = BusySpan(100.0, 200.0)
    with pytest.raises((AttributeError, TypeError)):
        span.title = "meeting"  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="end cannot precede start"):
        BusySpan(200.0, 100.0)
    with pytest.raises(ValueError, match="finite"):
        BusySpan(float("nan"), 100.0)


def test_loop_never_imports_calendar_exporter_or_source_path() -> None:
    """FR-002 / SPEC 0.8: pace's loop reads busy.json only, never the exporter or source file."""
    for name in ("__init__.py", "calendar_busy.py", "loop.py", "rules.py", "signals.py"):
        path = PACE_DIR / name
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "calendar_export" not in alias.name, f"{name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "calendar_export" not in mod, f"{name} imports from {mod}"
                for alias in node.names:
                    assert alias.name != "calendar_export", f"{name} imports calendar_export"
            elif isinstance(node, ast.Attribute):
                assert node.attr != "calendar_source_path", f"{name} accesses calendar_source_path"
            elif isinstance(node, ast.Name):
                assert node.id != "calendar_source_path", f"{name} references calendar_source_path"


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
