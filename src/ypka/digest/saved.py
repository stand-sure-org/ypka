"""The pages on disk, by name."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

NAME = re.compile(r"\d{4}-\d\d-\d\d-\d{6}")
_KEY = re.compile(rf"{NAME.pattern}/d\d+")


class NotAPage(Exception):
    """In words that hold nothing from the page."""


def names(pages: Path) -> list[str]:
    """Newest first."""
    found = (p.stem for p in pages.glob("*.json")) if pages.is_dir() else ()
    return sorted((n for n in found if NAME.fullmatch(n)), reverse=True)


def load(pages: Path, name: str) -> dict[str, Any]:
    if not NAME.fullmatch(name):
        raise NotAPage("that is not a page; list_pages names them")
    try:
        doc = json.loads((pages / f"{name}.json").read_text())
    except FileNotFoundError:
        raise NotAPage(f"there is no page {name}") from None
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict):
        raise NotAPage(f"page {name} cannot be read")
    return doc


def made_ms(name: str) -> int:
    """A page is named after the local time at which it was made."""
    return int(datetime.strptime(name, "%Y-%m-%d-%H%M%S").astimezone().timestamp() * 1000)


def key_of(page: str, item: Mapping[str, Any]) -> str:
    """Where the item was first shown, as page and id. It stays the same when a later page repeats
    the item under another id. Pages from before the marks have none, and count as the first."""
    key = item.get("key")
    return key if isinstance(key, str) and _KEY.fullmatch(key) else f"{page}/{item['id']}"
