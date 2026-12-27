"""SeeSaw's memos, read as ``seesaw-consumer`` through the durable ``ypka``.

The names and the settling rules are those of SeeSaw's contract pack
(``contracts/README.md`` and ``contracts/consumer/sample_consumer.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

import nats
from nats.errors import Error as NatsError
from nats.js.errors import NotFoundError

log = logging.getLogger(__name__)

DEFAULT_URL = "nats://127.0.0.1:4222"
USER = "seesaw-consumer"
PASSWORD_ENV = "SEESAW_NATS_CONSUMER_PASSWORD"  # noqa: S105 - the variable's name
INBOX_PREFIX = "_INBOX_seesaw_consumer"
API_PREFIX = "JS.SEESAW.API"
STREAM = "SEESAW_MEMOS"
DURABLE = "ypka"
BUCKET = "ax_contexts"
MAX_DELIVER = 5
BATCH = 32
"""Under the durable's 64 unsettled memos; each one takes milliseconds of its 30 s."""
RETRY_DELAY_S = 5.0
CONNECT_S = 5.0
MEMO_SCHEMA = "seesaw.memo/1"
EVENT_TYPES = frozenset({"focus", "selection", "content", "visual"})

Save = Callable[[Mapping[str, Any], Mapping[str, Any] | None], None]
"""Stores one memo and its payload (None when it has expired). Must be safe to repeat."""


def check_url(url: str) -> None:
    """Captured text is read from this Mac only (DESIGN 4). The message omits the URL, which may
    hold a password."""
    if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("the NATS address must be on loopback")


@asynccontextmanager
async def memos(url: str, password: str) -> AsyncIterator[tuple[Any, Any]]:
    """The bound pull subscription and the payload bucket."""
    check_url(url)

    async def quiet(exc: Exception) -> None:  # nats-py would log it, address included
        return None

    # nats-py tries a server that is down 60 times, even with allow_reconnect off.
    connecting = nats.connect(
        url,
        user=USER,
        password=password,
        inbox_prefix=INBOX_PREFIX,
        name="ypka-digest",
        allow_reconnect=False,
        connect_timeout=CONNECT_S,
        error_cb=quiet,
    )
    nc = await asyncio.wait_for(connecting, CONNECT_S)
    try:
        js = nc.jetstream(prefix=API_PREFIX)
        sub = await js.pull_subscribe_bind(durable=DURABLE, stream=STREAM)
        yield sub, await js.key_value(BUCKET)
    finally:  # flush, then close: drain() stalls on a pull subscription
        with contextlib.suppress(NatsError, TimeoutError):
            await nc.flush(timeout=5)
        await nc.close()


async def drain(sub: Any, kv: Any, save: Save, *, idle_s: float = 2.0) -> Counter[str]:
    """Settle every memo waiting on the durable; returns when none came for ``idle_s``."""
    outcomes: Counter[str] = Counter()
    while True:
        try:
            batch = await sub.fetch(BATCH, timeout=idle_s)
        except TimeoutError:
            return outcomes
        for msg in batch:
            try:
                outcomes[await _settle(msg, kv, save)] += 1
            except (NatsError, TimeoutError):  # the ack failed: redelivered, and saved again
                outcomes["settle_error"] += 1


async def _settle(msg: Any, kv: Any, save: Save) -> str:
    memo = _memo(msg.data)
    if memo is None:
        await msg.term()
        return "poison"
    if memo.get("schema") != MEMO_SCHEMA or memo.get("event_type") not in EVENT_TYPES:
        await msg.ack_sync()
        return "skipped"
    key = _key(memo)
    if key is None:
        await msg.term()
        return "poison"
    try:
        try:
            payload = json.loads((await kv.get(key)).value)
        except NotFoundError:  # aged out or evicted: a normal outcome, the memo alone is kept
            payload = None
        save(memo, payload)
    except Exception as exc:
        last = msg.metadata.num_delivered >= MAX_DELIVER
        log.warning("memo %s (%s)", "lost" if last else "will be retried", type(exc).__name__)
        if last:
            await msg.term()
            return "lost"
        await msg.nak(delay=RETRY_DELAY_S)
        return "retry"
    await msg.ack_sync()  # only now: a crash before this delivers the memo again
    return "saved" if payload is not None else "saved without text"


def _memo(data: bytes) -> dict[str, Any] | None:
    try:
        doc = json.loads(data)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _key(memo: Mapping[str, Any]) -> str | None:
    ref, ts = memo.get("payload_ref"), memo.get("ts_ms")
    if not isinstance(memo.get("id"), str) or not isinstance(ref, str):
        return None
    if not isinstance(ts, int) or isinstance(ts, bool):
        return None
    bucket, _, key = ref.partition("/")
    return key if bucket == BUCKET and key and "/" not in key else None
