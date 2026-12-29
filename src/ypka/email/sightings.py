"""SeeSaw's events of a time span, from Schaumbett's local service (the email DESIGN, section 5).

Never through the durable ``ypka``, which is the digest's (D11). The snippet each hit carries is
dropped here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import nats
from nats.errors import Error as NatsError

from ypka.email.exposure import Sighting

URL = "nats://127.0.0.1:4222"
USER = "seesaw-consumer"
PASSWORD_ENV = "SEESAW_NATS_CONSUMER_PASSWORD"  # noqa: S105 - the variable's name
INBOX_PREFIX = "_INBOX_seesaw_consumer"
CONNECT_S = 5.0
ANSWER_S = 20.0
PAGE = 50
"""The most Schaumbett returns to one request."""

Ask = Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
"""Sends a request to ``schaumbett.v1.<what>`` and returns the answer."""


class Incomplete(Exception):
    """Not everything could be read. The message quotes nothing."""


@asynccontextmanager
async def schaumbett(password: str, url: str = URL) -> AsyncIterator[Ask]:
    """Schaumbett's local service. What fails is told by its type, since a message may quote."""
    if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("the NATS address must be on loopback")

    async def quiet(exc: Exception) -> None:  # nats-py would log it
        return None

    # nats-py tries a server that is down many times, even with allow_reconnect off.
    connecting = nats.connect(
        url,
        user=USER,
        password=password,
        inbox_prefix=INBOX_PREFIX,
        name="ypka-email",
        allow_reconnect=False,
        connect_timeout=CONNECT_S,
        error_cb=quiet,
    )
    try:
        nc = await asyncio.wait_for(connecting, CONNECT_S)
    except (NatsError, OSError) as exc:  # TimeoutError is an OSError
        raise Incomplete(f"no connection ({type(exc).__name__})") from None
    try:
        yield asker(nc)
    finally:
        await nc.close()


def asker(nc: Any) -> Ask:
    async def ask(what: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            data = json.dumps(body).encode()
            answer = await nc.request(f"schaumbett.v1.{what}", data, timeout=ANSWER_S)
            return json.loads(answer.data)
        except (NatsError, OSError, ValueError) as exc:
            raise Incomplete(f"no answer from Schaumbett ({type(exc).__name__})") from None

    return ask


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
