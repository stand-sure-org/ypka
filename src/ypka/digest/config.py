"""``config.toml`` in the digest's directory: what is true of one Mac and not of the code."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

OTHER = "other"
"""Where the models put what belongs to no listed project."""


@dataclass(frozen=True, slots=True)
class Config:
    projects: tuple[str, ...]
    writer: str = "qwen3-coder:30b"
    checker: str = "gemma4:latest"
    ollama: str = "http://127.0.0.1:11434"


def load(directory: Path) -> Config:
    path = directory / "config.toml"
    try:
        doc = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ValueError(f'write {path} first, with projects = ["name", ...]') from None
    except ValueError as exc:
        raise ValueError(f"{path} cannot be read: {exc}") from None
    projects = doc.pop("projects", None)
    if (
        not isinstance(projects, list)
        or not projects
        or not all(isinstance(p, str) and p for p in projects)
    ):
        raise ValueError(f"{path}: projects must be a list of names")
    if unknown := set(doc) - {f.name for f in fields(Config)}:
        raise ValueError(f"{path}: unknown setting {', '.join(sorted(unknown))}")
    if not all(isinstance(v, str) for v in doc.values()):
        raise ValueError(f"{path}: every setting but projects must be text")
    return Config(tuple(p for p in dict.fromkeys(projects) if p != OTHER), **doc)
