"""``config.toml`` in the digest's directory: what is true of one Mac and not of the code."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from ypka.github.api import is_repository

OTHER = "other"
"""Where the models put what belongs to no listed project."""


@dataclass(frozen=True, slots=True)
class Config:
    projects: tuple[str, ...]
    writer: str = "qwen3-coder:30b"
    checker: str = "gemma4:latest"
    ollama: str = "http://127.0.0.1:11434"
    repositories: tuple[str, ...] = ()
    """``owner/name``, each listed by the owner. GitHub is asked about these and no others."""
    ignore_authors: tuple[str, ...] = ()
    """Whose pull requests do not wait for the owner, such as a bot's."""
    agents: str = ""
    """``local`` lets an agent read the pages. The owner promises that its model is local: this
    program cannot tell (DECISION Q6)."""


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
    for name in ("repositories", "ignore_authors"):
        value = doc.setdefault(name, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError(f"{path}: {name} must be a list of names")
        doc[name] = tuple(dict.fromkeys(value))
    if not all(is_repository(r) for r in doc["repositories"]):
        raise ValueError(f"{path}: repositories must be written as owner/name")
    if not all(isinstance(v, str | tuple) for v in doc.values()):
        raise ValueError(f"{path}: every other setting must be text")
    return Config(tuple(p for p in dict.fromkeys(projects) if p != OTHER), **doc)
