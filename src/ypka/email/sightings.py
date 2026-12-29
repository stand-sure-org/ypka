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
    """Every event of the span, oldest first; within a second, in the order Schaumbett has them.

    Times come back cut to whole seconds, so the next page starts at the end of the oldest second
    seen, and what comes twice is dropped. A page that brings nothing new means that one second
    fills a page and may hold more: that is an error, not a gap to pass over."""
    found: dict[str, Sighting] = {}
    end_ms = int(until * 1000)
    while True:
        body = {"since": str(int(since * 1000)), "until": str(end_ms), "limit": PAGE}
        answer = await ask("recent", body)
        hits = answer.get("hits") if isinstance(answer, Mapping) else None
        if not isinstance(hits, list):
            raise Incomplete("Schaumbett refused the request")
        page = [_sighting(h) for h in hits]
        new = [s for s in page if s.id not in found]
        found.update((s.id, s) for s in new)
        if len(page) < PAGE:
            return list(found.values())[::-1]  # they came newest first
        if not new:
            raise Incomplete("one second holds a page of events or more")
        end_ms = min(end_ms, int(min(s.at for s in page)) * 1000 + 999)


def _sighting(hit: Any) -> Sighting:
    try:
        key, texts = hit["id"], (hit["app"], hit["url"], hit["title"])
        at = datetime.fromisoformat(hit["captured_at"])
    except (KeyError, TypeError, ValueError):
        raise Incomplete("a hit does not look as agreed") from None
    fits = isinstance(key, str) and key and all(isinstance(t, str | None) for t in texts)
    if not fits or at.tzinfo is None:  # a time without its zone would be read as local
        raise Incomplete("a hit does not look as agreed")
    return Sighting(key, at.timestamp(), *texts)
