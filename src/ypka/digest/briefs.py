"""Which pull requests on the page get a brief (the prep agent's DESIGN)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from ypka.digest.items import Item, Key

_PULL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")


def waiting(items: Sequence[Item], repositories: Sequence[str]) -> dict[str, Key]:
    """By address, those that an item waiting on the owner names. Only listed repositories are
    asked about, and by their listed name."""
    listed = {r.lower(): r for r in repositories}
    out: dict[str, Key] = {}
    for item in items:
        if item.kind != "waiting on you" or item.over:
            continue
        for ref in item.named().values():
            m = _PULL.fullmatch(ref.url)
            if m and m[1].lower() in listed and ref.state not in ("merged", "closed"):
                out[ref.url] = (listed[m[1].lower()], int(m[2]))
    return out
