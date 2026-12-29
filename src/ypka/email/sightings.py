"""SeeSaw's events of a time span, from Schaumbett's local service (the email DESIGN, section 5).

Never through the durable ``ypka``, which is the digest's (D11). The snippet each hit carries is
dropped here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

from ypka.email.exposure import Sighting

PAGE = 50
"""The most Schaumbett returns to one request."""

Ask = Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
"""Sends a request to ``schaumbett.v1.<what>`` and returns the answer."""


class Incomplete(Exception):
    """Not everything could be read. The message quotes nothing."""


async def read(ask: Ask, since: float, until: float) -> list[Sighting]:
    """Every event of the span, oldest first.

    Times come back cut to whole seconds, so the next page starts at the end of the oldest second
    seen, and what comes twice is dropped. A page that brings nothing new means that one second
    holds more than a page: that is an error, not a gap to pass over."""
    found: dict[str, Sighting] = {}
    end_ms = int(until * 1000)
    while True:
        body = {"since": str(int(since * 1000)), "until": str(end_ms), "limit": PAGE}
        hits = (await ask("recent", body)).get("hits")
        if not isinstance(hits, list):
            raise Incomplete("Schaumbett refused the request")
        page = [_sighting(h) for h in hits]
        new = [s for s in page if s.id not in found]
        found.update((s.id, s) for s in new)
        if len(page) < PAGE:
            return sorted(found.values(), key=lambda s: s.at)
        if not new:
            raise Incomplete("one second holds more events than a page")
        end_ms = min(end_ms, int(min(s.at for s in page)) * 1000 + 999)


def _sighting(hit: Mapping[str, Any]) -> Sighting:
    try:
        at = datetime.fromisoformat(hit["captured_at"]).timestamp()
        return Sighting(hit["id"], at, hit["app"], hit["url"], hit["title"])
    except (KeyError, TypeError, ValueError):
        raise Incomplete("a hit does not look as agreed") from None
