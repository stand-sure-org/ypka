import json
from types import SimpleNamespace

import pytest
from nats.js.errors import KeyNotFoundError

from ypka.digest.seesaw import check_url, drain
from ypka.digest.store import Store

ID = "01M8XKMD40R45VVG034GY7T26B"
MEMO = {
    "schema": "seesaw.memo/1",
    "id": ID,
    "ts_ms": 1796290000000,
    "event_type": "content",
    "app": "Google Chrome",
    "payload_ref": f"ax_contexts/{ID}",
}
PAYLOAD = {"window": {"title": "Docs", "url": None}, "content": {"text": "a synthetic page"}}


class Msg:
    def __init__(self, doc, delivered=1, ack_error=None):
        self.data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        self.metadata = SimpleNamespace(num_delivered=delivered)
        self.settled = []
        self._ack_error = ack_error

    async def ack_sync(self):
        if self._ack_error:
            raise self._ack_error
        self.settled.append("ack")

    async def nak(self, delay):
        self.settled.append("nak")

    async def term(self):
        self.settled.append("term")


class Sub:
    def __init__(self, *batches):
        self._batches = list(batches)

    async def fetch(self, n, timeout):
        if not self._batches:
            raise TimeoutError
        return self._batches.pop(0)


class Kv:
    def __init__(self, docs=None, error=None):
        self._docs, self._error = docs or {}, error

    async def get(self, key):
        if self._error:
            raise self._error
        if key not in self._docs:
            raise KeyNotFoundError
        return SimpleNamespace(value=json.dumps(self._docs[key]).encode())


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    yield s
    s.close()


async def settle(store, msg, kv=None):
    return dict(await drain(Sub([msg]), kv or Kv({ID: PAYLOAD}), store.save))


async def test_every_batch_is_saved_then_acked(store):
    other = MEMO | {"id": "01B", "payload_ref": "ax_contexts/01B"}
    msgs = [Msg(MEMO), Msg(other)]
    got = await drain(Sub([msgs[0]], [msgs[1]]), Kv({ID: PAYLOAD, "01B": PAYLOAD}), store.save)
    assert got == {"saved": 2}
    assert [m.settled for m in msgs] == [["ack"], ["ack"]]
    assert len(store.events()) == 2


async def test_a_memo_is_not_acked_before_it_is_saved(store):
    msg, at_save = Msg(MEMO), []

    def save(memo, payload):
        at_save.append(list(msg.settled))
        store.save(memo, payload)

    await drain(Sub([msg]), Kv({ID: PAYLOAD}), save)
    assert at_save == [[]]
    assert msg.settled == ["ack"]


async def test_a_failed_ack_loses_nothing_and_repeats_nothing(store):
    assert await settle(store, Msg(MEMO, ack_error=TimeoutError())) == {"settle_error": 1}
    assert await settle(store, Msg(MEMO, delivered=2)) == {"saved": 1}
    assert len(store.events()) == 1


async def test_an_expired_payload_keeps_the_memo(store):
    assert await settle(store, Msg(MEMO), Kv()) == {"saved without text": 1}
    assert store.events()[0].app == "Google Chrome"


async def test_a_failed_read_is_retried_then_counted_as_lost(store):
    down = Kv(error=OSError("down"))
    first, last = Msg(MEMO), Msg(MEMO, delivered=5)
    assert await settle(store, first, down) == {"retry": 1}
    assert await settle(store, last, down) == {"lost": 1}
    assert (first.settled, last.settled) == (["nak"], ["term"])


@pytest.mark.parametrize(
    "doc",
    [
        b"not json",
        b"[]",
        MEMO | {"payload_ref": "other/01A"},
        MEMO | {"payload_ref": "ax_contexts/a/b"},
        MEMO | {"id": None},
        MEMO | {"ts_ms": True},
    ],
)
async def test_poison_is_terminated(store, doc):
    msg = Msg(doc)
    assert await settle(store, msg) == {"poison": 1}
    assert msg.settled == ["term"]


@pytest.mark.parametrize("change", [{"schema": "seesaw.memo/2"}, {"event_type": "new"}])
async def test_what_this_version_does_not_know_is_skipped(store, change):
    msg = Msg(MEMO | change)
    assert await settle(store, msg) == {"skipped": 1}
    assert msg.settled == ["ack"]
    assert store.events() == []


async def test_logs_hold_no_captured_text(store, caplog):
    await settle(store, Msg(MEMO), Kv(error=ValueError("a synthetic page")))
    assert caplog.text
    assert "synthetic" not in caplog.text


@pytest.mark.parametrize("url", ["nats://nats.example.com:4222", "nats://10.0.0.5:4222"])
def test_only_loopback(url):
    with pytest.raises(ValueError, match="loopback") as err:
        check_url(url)
    assert url not in str(err.value)
