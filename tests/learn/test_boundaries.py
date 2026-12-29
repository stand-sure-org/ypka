"""Boundary tests for FR-012: stdlib-only and zero domain coupling in ypka.learn."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

LEARN_DIR = Path(__file__).resolve().parents[2] / "src" / "ypka" / "learn"

FORBIDDEN_WORDS = (
    "email",
    "mail",
    "sender",
    "subject",
    "inbox",
    "reply",
    "replied",
    "proton",
    "gmail",
    "hermod",
    "huginn",
    "digest",
    "github",
    "pull",
    "seesaw",
    "schaumbett",
    "prep",
    "triage",
    "message",
)


def _learn_files() -> list[Path]:
    files = sorted(LEARN_DIR.glob("*.py"))
    assert files, f"no python files found under {LEARN_DIR}"
    return files


def test_only_stdlib_and_self_imports() -> None:
    allowed_stdlib = set(sys.stdlib_module_names)
    for path in _learn_files():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root in allowed_stdlib or alias.name.startswith("ypka.learn"), (
                        f"{path.name}: disallowed import {alias.name!r}"
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                module = node.module or ""
                root = module.split(".")[0]
                assert root in allowed_stdlib or module.startswith("ypka.learn"), (
                    f"{path.name}: disallowed from-import {module!r}"
                )


def test_no_domain_words_anywhere_in_learn_package() -> None:
    pattern = re.compile(r"\b(?:" + "|".join(FORBIDDEN_WORDS) + r")\b", re.IGNORECASE)
    for path in _learn_files():
        text = path.read_text()
        matches = pattern.findall(text)
        assert not matches, f"{path.name} contains domain words: {sorted(set(matches))}"
